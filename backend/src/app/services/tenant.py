"""Deleting a manager's whole space: cars with everything that hangs from them, member accounts, geofences, Ebro account and files."""
from __future__ import annotations

import logging
import os
import uuid
from typing import Dict, List, Optional

from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AppUser,
    AuthSession,
    Base,
    CatalogEntry,
    ChargePoint,
    ChargingSession,
    DeviceAccess,
    Drive,
    DrivePosition,
    EbroAccount,
    Geofence,
    Invite,
    MaintenanceItem,
    MaintenanceLog,
    MqttLink,
    NotificationConfig,
    NotificationLog,
    PasskeyCredential,
    PasswordReset,
    PushSubscription,
    Vehicle,
    VehicleDocument,
)
from app.db.session import async_session_factory
from app.security.access import first_manager_id
from app.services import uploads
from app.services.accounts import remove_vehicle_data
from app.services.ebro_sessions import remove_account_session

_LOGGER = logging.getLogger(__name__)


async def delete_member(session: AsyncSession, member_id: int) -> None:
    """Deletes one account with everything keyed by it (sessions, links, devices, passkeys, notification channels and history)."""
    await session.execute(delete(AuthSession).where(AuthSession.user_id == member_id))
    await session.execute(delete(DeviceAccess).where(DeviceAccess.user_id == member_id))
    await session.execute(delete(PushSubscription).where(PushSubscription.user_id == member_id))
    await session.execute(delete(PasskeyCredential).where(PasskeyCredential.user_id == member_id))
    await session.execute(delete(PasswordReset).where(PasswordReset.user_id == member_id))
    await session.execute(delete(NotificationConfig).where(NotificationConfig.user_id == member_id))     # holds channel tokens
    await session.execute(delete(NotificationLog).where(NotificationLog.user_id == member_id))
    await session.execute(delete(MqttLink).where(MqttLink.user_id == member_id))                         # holds the broker's password
    # What the account proposed to the shared catalogue stays (it is everybody's, and approved by the admin), without its author
    await session.execute(update(CatalogEntry).where(CatalogEntry.proposed_by == member_id).values(proposed_by=None))
    # The invitation it used stays as used, without the account: ids are never reused now, but an invitation pointing at a deleted
    # account was shown as used by whoever got that id next (09-12-2026)
    await session.execute(update(Invite).where(Invite.used_by == member_id).values(used_by=None))
    await session.execute(delete(AppUser).where(AppUser.id == member_id))


async def delete_vehicles(session: AsyncSession, vins: List[str]) -> None:
    """Deletes cars with everything that hangs from them (history, expenses, parts, links...) and their files. Does not commit."""
    if not vins:
        return
    # files on disk first (their names come from rows that are about to go)
    photos = [p for (p,) in (await session.execute(select(Vehicle.photo_filename).where(Vehicle.vin.in_(vins)))).all() if p]
    invoices = [i for (i,) in (await session.execute(
        select(MaintenanceLog.invoice_filename).join(MaintenanceItem, MaintenanceLog.item_id == MaintenanceItem.id)
        .where(MaintenanceItem.vin.in_(vins)))).all() if i]
    documents = [d for (d,) in (await session.execute(select(VehicleDocument.filename).where(VehicleDocument.vin.in_(vins)))).all() if d]

    # children keyed by something other than the vin
    await session.execute(delete(DrivePosition).where(DrivePosition.drive_id.in_(select(Drive.id).where(Drive.vin.in_(vins)))))
    await session.execute(delete(ChargePoint).where(ChargePoint.charging_session_id.in_(select(ChargingSession.id).where(ChargingSession.vin.in_(vins)))))
    await session.execute(delete(MaintenanceLog).where(MaintenanceLog.item_id.in_(select(MaintenanceItem.id).where(MaintenanceItem.vin.in_(vins)))))
    # every other table with a `vin` column (a new one is covered automatically)
    for table in Base.metadata.sorted_tables:
        if "vin" in table.c and table.name != "vehicles":
            await session.execute(delete(table).where(table.c.vin.in_(vins)))
    await session.execute(delete(Vehicle).where(Vehicle.vin.in_(vins)))

    for folder, names in ((uploads.PHOTOS_FOLDER, photos), (uploads.INVOICES_FOLDER, invoices), (uploads.DOCUMENTS_FOLDER, documents)):
        for name in names:
            uploads.remove(folder, name)
    for vin in vins:                      # its folder: an old copy of the Ebro session and the taskId are credentials
        try:
            remove_vehicle_data(vin)
        except ValueError:
            pass


async def release_vin(session: AsyncSession, vehicle: Vehicle) -> str:
    """Moves a car **without an Ebro account** to a generated VIN, keeping its owner and everything that hangs from it, so that the
    VIN it carried is free again. Returns the new VIN. Does not commit.

    A manual car's `vin` is an internal id, but an imported account brings its cars with the VIN written in the file, and that
    file can be edited: a VIN typed there used to stay «taken», and the real owner's Ebro account then skipped the car. Whoever
    proves the car with its Ebro account wins; the imported car stays with its history under a new id and keeps the old VIN as
    its (informative) chassis number.

    Order matters where foreign keys are enforced: the copy exists before its children point at it, and the old row goes last."""
    if not vehicle.is_manual:
        raise ValueError("only a car without an Ebro account can be moved")
    old_vin, old_id = vehicle.vin, vehicle.id
    new_vin = f"MAN{uuid.uuid4().hex[:14].upper()}"
    values = {c.name: getattr(vehicle, c.name) for c in Vehicle.__table__.columns if c.name not in ("id", "vin")}
    values["chassis_number"] = values.get("chassis_number") or old_vin[:32]
    session.expunge(vehicle)
    await session.execute(insert(Vehicle.__table__).values(vin=new_vin, **values))
    for table in Base.metadata.sorted_tables:
        if "vin" in table.c and table.name != "vehicles":
            await session.execute(update(table).where(table.c.vin == old_vin).values(vin=new_vin))
    await session.execute(delete(Vehicle.__table__).where(Vehicle.__table__.c.id == old_id))
    # Something a person did (an edited import file, or a car that changed hands), not a fault of the code
    _LOGGER.warning("Car %s of manager #%s had no Ebro account and its VIN was claimed by one: moved to %s.",
                    old_vin[-6:], values.get("owner_id"), new_vin, extra={"telemetry": False})
    return new_vin


async def delete_manager_space(session: AsyncSession, manager_id: int) -> Dict[str, int]:
    """Deletes everything of a manager (and the manager). Returns what was removed, for the audit log. Does not commit."""
    vins: List[str] = [v for (v,) in (await session.execute(select(Vehicle.vin).where(Vehicle.owner_id == manager_id))).all()]
    member_ids = [m for (m,) in (await session.execute(select(AppUser.id).where(AppUser.parent_id == manager_id))).all()]
    await delete_vehicles(session, vins)
    for member_id in member_ids:
        await delete_member(session, member_id)
    await session.execute(delete(Geofence).where(Geofence.owner_id == manager_id))
    accounts = [a for (a,) in (await session.execute(select(EbroAccount.id).where(EbroAccount.user_id == manager_id))).all()]
    await session.execute(delete(EbroAccount).where(EbroAccount.user_id == manager_id))
    for account_id in accounts:          # the Ebro session its cars shared (services/ebro_sessions.py)
        remove_account_session(account_id)
    await delete_member(session, manager_id)
    removed = {"vehicles": len(vins), "members": len(member_ids)}
    # Something a person decided, not a fault of the code: it stays in the log and is not reported to the project
    _LOGGER.warning("Space of manager #%s deleted: %s", manager_id, removed, extra={"telemetry": False})
    return removed


async def vins_of(session: AsyncSession, manager_id: int) -> List[str]:
    return [v for (v,) in (await session.execute(select(Vehicle.vin).where(Vehicle.owner_id == manager_id))).all()]


def forget_vehicle_state(vin: str) -> None:
    """What the server keeps in memory about a car that no longer exists: its session and PIN, its last reading (position
    included) and the open trip or charge the detectors were following. Without this it would stay until the next restart, and a
    car registered again would inherit the trip of rows that are gone."""
    from app.services import cloud_health, vehicle_runtime

    # What the server remembers about a car is one object (services/vehicle_runtime.py; structure audit A2, step 3): dropping it
    # forgets all of it and cancels a read still queued or under way. The outage detector counts the cars whose reads failed in
    # the current episode: a deleted car no longer counts. tests/test_forget_vehicle_state.py fails if a module keeps something
    # per car anywhere else.
    vehicle_runtime.forget(vin)
    cloud_health.forget(vin)


async def _forget_in_mqtt(owner_id: Optional[int], vins: List[str]) -> None:
    """Home Assistant removes the deleted cars: on their manager's own broker, and on the server's `.env` broker when it published
    them (it may hold only the operator's cars: another manager's VIN is never written there)."""
    from app.config import settings
    from app.services.mqtt_hub import MqttHub
    from app.services.mqtt_publisher import MqttPublisher

    hub = MqttHub.get_instance()
    env_scope = False
    if settings.MQTT_ENABLED and owner_id is not None:
        if settings.MQTT_PUBLISH_SCOPE == "all":
            env_scope = True
        else:
            async with async_session_factory() as session:
                env_scope = owner_id == await first_manager_id(session)
    for vin in vins:
        hub.forget_vehicle(owner_id, vin)
        if env_scope or MqttPublisher.knows(vin):
            MqttPublisher.forget_vehicle(vin)


async def release_vehicle_runtime(owner_id: Optional[int], vins: List[str]) -> None:
    """Everything still running for cars that have just been deleted (after the commit), in one place (data review of
    01-12-2026, D4): their memory (`forget_vehicle_state`, which also keeps late tasks from bringing them back), their entities
    in Home Assistant, the live channel that listened to one of them, and their Traccar subscriptions. What is polled for the
    other cars does not change. Each step on its own: the data is already gone, so a failure in one must not skip the rest."""
    from app.services.car_events import CarEventHub
    from app.services.poller import VehiclePoller
    from app.services.traccar import TraccarHub

    for vin in vins:
        forget_vehicle_state(vin)
    steps = (("Home Assistant", lambda: _forget_in_mqtt(owner_id, vins)),
             ("car channel", lambda: CarEventHub.get_instance().forget_vehicles(vins, VehiclePoller.get_instance())),
             ("Traccar", lambda: TraccarHub.get_instance().forget_vehicles(vins)))
    for name, step in steps:
        try:
            await step()
        except Exception as exc:                              # noqa: BLE001
            _LOGGER.warning("Deleted car(s) of manager #%s: could not release the %s: %s", owner_id, name, type(exc).__name__)


async def release_manager_runtime(manager_id: int, vins: List[str]) -> None:
    """Closes what was running for a manager whose space has just been deleted (after the commit): the car's live channel and
    its «stopped» mark, the cars (`release_vehicle_runtime`: their memory and their Home Assistant entities, removed while the
    manager's broker is still connected), the link to their MQTT broker and their Traccar connections."""
    from app.config import get_data_dir
    from app.services.car_events import CarEventHub
    from app.services.mqtt_hub import MqttHub
    from app.services.traccar import TraccarHub

    hub = CarEventHub.get_instance()
    try:
        await hub.stop_owner(manager_id)
    except Exception as exc:                                  # noqa: BLE001 — the data is already gone: the rest still has to be closed
        _LOGGER.warning("Could not stop the car channel of the deleted manager #%s: %s", manager_id, type(exc).__name__)
    hub.forget_owner(manager_id)
    try:
        os.remove(os.path.join(get_data_dir(), "car_channel", f"stopped-{manager_id}"))
    except OSError:
        pass
    await release_vehicle_runtime(manager_id, vins)
    for reload in (lambda: MqttHub.get_instance().reload_user(manager_id), lambda: TraccarHub.get_instance().reload()):
        try:
            await reload()
        except Exception as exc:                              # noqa: BLE001
            _LOGGER.warning("Could not close a connection of the deleted manager #%s: %s", manager_id, type(exc).__name__)
