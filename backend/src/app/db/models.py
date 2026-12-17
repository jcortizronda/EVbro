"""SQLAlchemy database models for EVbro."""
from __future__ import annotations

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import DeclarativeBase, relationship, validates

from app.db.types import EncryptedJSON, EncryptedText
from app.security import crypto
from app.timeutil import utcnow

# BIGINT on PostgreSQL; on SQLite (tests only) a BIGINT key does not autoincrement, so INTEGER
# is used there. Nothing changes in production.
BigIntPK = BigInteger().with_variant(Integer, "sqlite")


class Base(DeclarativeBase):
    pass


class Vehicle(Base):
    __tablename__ = "vehicles"
    owner_id = Column(Integer, ForeignKey("app_users.id", ondelete="SET NULL"), index=True, nullable=True)   # exactly one owner; None = nobody (fail closed)
    is_manual = Column(Boolean, default=False, nullable=False, server_default="false")   # no Ebro account: no polling, no commands

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), unique=True, index=True, nullable=False)
    name = Column(String(100), default="Ebro")
    model = Column(String(100), default="Ebro Auto")
    brand = Column(String(50), default="Ebro")
    license_plate = Column(String(20), nullable=True)
    chassis_number = Column(String(32), nullable=True)        # manual cars only, informative: their `vin` is an internal id and never changes

    # vehicle settings (Ajustes → Cuenta → Vehículo)
    registration_date = Column(DateTime, nullable=True)       # registration date: the ITV counts from it
    delivery_date = Column(DateTime, nullable=True)           # delivery date: the official plan's month intervals count from it
    battery_capacity_kwh = Column(Float, default=19.27, nullable=False, server_default="19.27")   # usable; estimates kWh from the battery %
    fuel_tank_liters = Column(Float, default=50.0, nullable=False, server_default="50")   # used to estimate a refuel's litres (tank % × capacity)
    # share of the grid energy lost while charging (0-40 %): a tariff bills the grid's kWh, EVbro only knows the battery's (audit A1)
    charge_loss_pct = Column(Float, default=0.0, nullable=False, server_default="0")
    # gasoline | diesel | phev | ev: what the interface shows (Energía and the battery only for phev/ev; Repostajes and the tank not for ev)
    fuel_type = Column(String(10), nullable=False, default="phev", server_default="phev")

    @property
    def has_tank(self) -> bool:
        """False for a fully electric car (`fuel_type` «ev»): nothing about petrol applies to it (refuels, the tank, its alert)."""
        return self.fuel_type != "ev"

    # vehicle profile (Ajustes → Vehículo)
    model_year = Column(Integer, nullable=True)
    purchase_price = Column(Float, nullable=True)             # € paid for the car
    purchase_odometer = Column(Float, default=0.0, nullable=False, server_default="0")    # km when bought (0 if new): base of the cost per km
    # the car's loan, all optional (services/financing.py; migration 0067): no amount means not financed
    loan_amount = Column(Float, nullable=True)                # € financed
    loan_rate_pct = Column(Float, nullable=True)              # TIN (yearly nominal rate, %)
    loan_months = Column(Integer, nullable=True)              # number of monthly payments, without the final one
    loan_first_payment = Column(DateTime, nullable=True)      # day of the first monthly payment (a calendar day, like the other dates)
    loan_signed = Column(DateTime, nullable=True)             # day the money was paid out: the first period's interest (migration 0068)
    loan_payment = Column(Float, nullable=True)               # monthly payment as the contract says it; empty: computed from the TIN
    loan_balloon = Column(Float, nullable=True)               # final payment / guaranteed future value («multiopción»), one month after the last
    loan_opening_fee = Column(Float, nullable=True)           # opening fee (€), when not a percentage
    loan_opening_fee_pct = Column(Float, nullable=True)       # opening fee as a % of the amount financed (0-10; migration 0069)
    loan_linked_costs = Column(Float, nullable=True)          # insurance and other costs tied to the loan (€, total)
    insurance_company = Column(String(100), nullable=True)
    insurance_policy = Column(String(60), nullable=True)
    insurance_coverage = Column(String(40), nullable=True)           # third party, extended third party, comprehensive…
    insurance_renewal_date = Column(DateTime, nullable=True)         # next renewal: EVbro sends a notice before it
    insurance_assistance_phone = Column(String(30), nullable=True)
    trim = Column(String(60), nullable=True)                         # version / trim level
    color = Column(String(40), nullable=True)
    env_label = Column(String(10), nullable=True)                    # DGT environmental label (0, ECO, C, B)
    tyre_front_size = Column(String(30), nullable=True)       # p. ej. 235/55 R19
    tyre_rear_size = Column(String(30), nullable=True)
    tyre_front_pressure_bar = Column(Float, nullable=True)    # reference pressure (cold)
    tyre_rear_pressure_bar = Column(Float, nullable=True)
    tyre_pressure_tolerance_pct = Column(Float, default=10.0, nullable=False, server_default="10")   # notice if it strays more than this % from the reference
    fuel_low_threshold = Column(Integer, default=15, nullable=False, server_default="15")      # car setting: warn at or below this fuel %
    low_battery_threshold = Column(Integer, default=20, nullable=False, server_default="20")    # car setting: warn at or below this battery %
    photo_filename = Column(String(120), nullable=True)       # in DATA_DIR/vehicle_photos
    photo_size = Column(Integer, nullable=True)               # plaintext bytes of the photo (storage quota of the owner)
    reported_keys = Column(JSON, nullable=True)               # raw keys the cloud has ever sent for this car: what it can show (varies by model)
    rejected_commands = Column(JSON, nullable=True)           # command keys the cloud refused with A00084 (no permission on this car); an accepted send clears them
    # permission ids the brand's cloud denies this car (`queryVehicleAuthority`, state 0; core/permissions.py), read at most once a
    # day (services/vehicle_permissions.py). None = never read: everything is shown and sent as before.
    denied_permissions = Column(JSON, nullable=True)
    permissions_at = Column(DateTime, nullable=True)          # when they were last read

    # current operating state (asleep, parked, driving, charging, offline)
    state = Column(String(30), default="parked")
    last_seen = Column(DateTime, nullable=True)

    # cache of the last known state
    odometer = Column(Float, default=0.0)
    battery_level = Column(Float, default=0.0)
    electric_range_km = Column(Float, default=0.0)
    total_range_km = Column(Float, default=0.0)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    address = Column(String(255), nullable=True)

    # vehicle-specific API credentials (cached tokens)
    car_token = Column(String(255), nullable=True)       # no longer stored (29-11-2026): EVbro never used it; kept as a column for a rollback
    tuserid = Column(String(100), nullable=True)

    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    @property
    def photo_url(self) -> str | None:
        """URL of the vehicle photo (the file name goes in `v` so the browser reloads it when it changes)."""
        return f"/api/vehicles/{self.vin}/photo?v={self.photo_filename}" if self.photo_filename else None

    @property
    def unsupported_commands(self) -> list[str]:
        """The catalogue commands this car cannot do, as its cloud says (`denied_permissions`): the interface hides their controls.
        Empty while the permissions are unknown."""
        from app.core.catalog import CMD_MAP
        from app.core.permissions import unsupported_commands
        return unsupported_commands(CMD_MAP, self.denied_permissions)

    # relationships
    snapshots = relationship("TelemetrySnapshot", back_populates="vehicle", cascade="all, delete-orphan")
    drives = relationship("Drive", back_populates="vehicle", cascade="all, delete-orphan")
    charging_sessions = relationship("ChargingSession", back_populates="vehicle", cascade="all, delete-orphan")
    commands = relationship("CommandAudit", back_populates="vehicle", cascade="all, delete-orphan")
    maintenance_items = relationship("MaintenanceItem", back_populates="vehicle", cascade="all, delete-orphan")


class TelemetrySnapshot(Base):
    """Periodic telemetry snapshots."""
    __tablename__ = "telemetry_snapshots"
    # «this car, newest first»: most reads of the table (performance audit of 27-11-2026, B5; migration 0044)
    __table_args__ = (Index("ix_telemetry_snapshots_vin_timestamp", "vin", "timestamp"),)

    id = Column(BigIntPK, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    timestamp = Column(DateTime, index=True, default=utcnow, nullable=False)

    online_status = Column(Boolean, default=False)
    state = Column(String(30), default="parked")

    # levels and range
    battery_level = Column(Float, nullable=True)      # % SOC
    electric_range_km = Column(Float, nullable=True)  # km
    total_range_km = Column(Float, nullable=True)     # km
    fuel_level = Column(Float, nullable=True)         # litres or %
    odometer_km = Column(Float, nullable=True)        # total km
    speed_kmh = Column(Float, default=0.0)            # km/h

    # GPS position
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    altitude = Column(Float, nullable=True)
    heading = Column(Float, nullable=True)

    # temperatures and climate
    outside_temp = Column(Float, nullable=True)
    inside_temp = Column(Float, nullable=True)
    climate_on = Column(Boolean, default=False)
    target_temp = Column(Float, nullable=True)

    # charging and electrical system
    battery_voltage = Column(Float, nullable=True)
    battery_current = Column(Float, nullable=True)
    charge_power_kw = Column(Float, nullable=True)
    is_charging = Column(Boolean, default=False)
    cable_connected = Column(Boolean, default=False)
    fast_charging = Column(Boolean, default=False)
    remaining_charge_time_min = Column(Integer, nullable=True)

    # body parts and locks
    is_locked = Column(Boolean, default=True)
    doors = Column(JSON, nullable=True)               # {'fl': 0, 'fr': 0, 'rl': 0, 'rr': 0, 'trunk': 0, 'hood': 0}
    windows = Column(JSON, nullable=True)             # {'fl': 0, 'fr': 0, 'rl': 0, 'rr': 0, 'sunroof': 0}
    tyre_pressures = Column(JSON, nullable=True)      # {'fl': 290, 'fr': 288, 'rl': 285, 'rr': 290} in kPa
    tyre_temps = Column(JSON, nullable=True)          # {'fl': 34, 'fr': 35, 'rl': 33, 'rr': 34} in °C

    raw_data = Column(JSON, nullable=True)            # raw payload from the backend/MQTT

    vehicle = relationship("Vehicle", back_populates="snapshots")


class Drive(Base):
    """Completed drive."""
    __tablename__ = "drives"
    # «this car, newest first»: most reads of the table (performance audit of 27-11-2026, B5; migration 0044)
    __table_args__ = (Index("ix_drives_vin_start_time", "vin", "start_time"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)

    start_time = Column(DateTime, nullable=False, index=True)
    end_time = Column(DateTime, nullable=True, index=True)

    start_address = Column(String(255), nullable=True)
    end_address = Column(String(255), nullable=True)

    start_lat = Column(Float, nullable=True)
    start_lon = Column(Float, nullable=True)
    end_lat = Column(Float, nullable=True)
    end_lon = Column(Float, nullable=True)

    start_geofence_id = Column(Integer, ForeignKey("geofences.id", ondelete="SET NULL"), nullable=True)
    end_geofence_id = Column(Integer, ForeignKey("geofences.id", ondelete="SET NULL"), nullable=True)

    distance_km = Column(Float, default=0.0)
    duration_seconds = Column(Integer, default=0)

    speed_max_kmh = Column(Float, default=0.0)
    speed_avg_kmh = Column(Float, default=0.0)

    start_battery_pct = Column(Float, nullable=True)
    end_battery_pct = Column(Float, nullable=True)
    battery_used_pct = Column(Float, default=0.0)
    energy_consumed_kwh = Column(Float, default=0.0)

    start_fuel = Column(Float, nullable=True)
    end_fuel = Column(Float, nullable=True)
    fuel_used_l = Column(Float, default=None)          # None = the tank was not read at both ends (0 said «electric» without knowing it, E18)
    fuel_refuelled_pct = Column(Float, default=0.0, nullable=True)   # tank points put in at a pump stop during the trip

    outside_temp_avg = Column(Float, nullable=True)
    max_power_kw = Column(Float, default=0.0)
    climate_used = Column(Boolean, default=False)
    notes = Column(Text, nullable=True)

    start_odometer = Column(Float, nullable=True)
    end_odometer = Column(Float, nullable=True)
    # the car's electric-only odometer («Cuentakilómetros EV», `electricRange`) at both ends: their difference is the trip's
    # electric kilometres (services/stats.py, `ev_km`). NULL when the car did not report it.
    start_ev_odometer = Column(Float, nullable=True)
    end_ev_odometer = Column(Float, nullable=True)
    # The petrol engine ran at some point of the trip (a reading with it on, the battery charging without the cable, or an EV odometer
    # 2 km short of the total): such a trip is not electric even if the tank gauge did not drop (calculations A5). None = before 0045
    engine_seen = Column(Boolean, nullable=True)
    # the drive was detected with the car already moving: the start time, position, odometer and battery are those of the
    # last reading while parked (see services/trip_detector.py)
    start_estimated = Column(Boolean, default=False, nullable=False, server_default="false")
    # EVbro did not see this trip: the car was read off before and after it with more km in between (it slept between two readings
    # and its live channel was stopped). Km, battery and fuel are the difference between those readings; times are estimated and
    # there is no route (services/trip_detector.py, `_record_unseen_drive`)
    unseen = Column(Boolean, default=False, nullable=False, server_default="false")

    positions = relationship("DrivePosition", back_populates="drive", cascade="all, delete-orphan", order_by="DrivePosition.timestamp")
    vehicle = relationship("Vehicle", back_populates="drives")


class DrivePosition(Base):
    """GPS points and telemetry along a drive, to draw the route."""
    __tablename__ = "drive_positions"

    id = Column(BigIntPK, primary_key=True, autoincrement=True)
    drive_id = Column(Integer, ForeignKey("drives.id", ondelete="CASCADE"), index=True, nullable=False)
    timestamp = Column(DateTime, nullable=False, index=True)

    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    altitude = Column(Float, nullable=True)
    heading = Column(Float, nullable=True)
    speed_kmh = Column(Float, default=0.0)
    battery_pct = Column(Float, nullable=True)
    fuel_pct = Column(Float, nullable=True)          # fuel level (%); NULL: a point from before 14-12-2026, or a GPS fix
    engine_on = Column(Boolean, nullable=True)       # petrol engine running (`engineState`); NULL: not reported, before 15-12-2026, or a GPS fix
    power_kw = Column(Float, nullable=True)

    drive = relationship("Drive", back_populates="positions")


class ChargingSession(Base):
    """Completed charging session."""
    __tablename__ = "charging_sessions"
    # «this car, newest first»: most reads of the table (performance audit of 27-11-2026, B5; migration 0044)
    __table_args__ = (Index("ix_charging_sessions_vin_start_time", "vin", "start_time"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)

    start_time = Column(DateTime, nullable=False, index=True)
    end_time = Column(DateTime, nullable=True, index=True)

    address = Column(String(255), nullable=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    geofence_id = Column(Integer, ForeignKey("geofences.id", ondelete="SET NULL"), nullable=True)

    start_battery_pct = Column(Float, nullable=True)
    end_battery_pct = Column(Float, nullable=True)
    start_range_km = Column(Float, nullable=True)
    end_range_km = Column(Float, nullable=True)
    kwh_added = Column(Float, default=0.0)
    kwh_used = Column(Float, nullable=True)
    duration_seconds = Column(Integer, default=0)

    max_charge_power_kw = Column(Float, default=0.0)
    charge_cost = Column(Float, default=0.0)
    cost_mode = Column(String(50), nullable=True)  # fixed, free, time_of_use, pvpc
    # AC (slow, the default) or DC fast charge: detected from the fast-charging gun flag or a power above AC levels, editable by hand
    charge_type = Column(String(4), nullable=True)
    effective_cost_per_kwh = Column(Float, nullable=True)
    # What the user typed when pricing it by hand: «total» (the invoice's €; it never changes) or «price» (€/kWh; the total follows
    # the energy). NULL: not typed, or typed before 01-12-2026, when nothing told them apart (data review D8; migration 0053)
    cost_typed = Column(String(8), nullable=True)
    # Typed by the user or imported from a file (services/manual_charges.py), not detected from the car: a charge from before
    # EVbro, or one it missed. `kwh_added` is then what the charger or the invoice says; there is no curve and no start/end %.
    manual = Column(Boolean, default=False, nullable=False, server_default="false")
    date_unknown = Column(Boolean, default=False, nullable=False, server_default="false")     # the user did not know the day: `start_time` is a placeholder
    battery_gain_pct = Column(Float, nullable=True)                   # «+70 %» as typed (manual charges have no start and end)
    import_batch = Column(String(32), nullable=True, index=True)      # the file import it came with, to undo it whole

    points = relationship("ChargePoint", back_populates="charging_session", cascade="all, delete-orphan", order_by="ChargePoint.timestamp")
    vehicle = relationship("Vehicle", back_populates="charging_sessions")


class Expense(Base):
    """Car expense that is neither a maintenance intervention nor a refuel nor a charge: insurance, taxes, garage…"""
    __tablename__ = "expenses"
    # «this car, newest first»: most reads of the table (performance audit of 27-11-2026, B5; migration 0044)
    __table_args__ = (Index("ix_expenses_vin_date", "vin", "date"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    date = Column(DateTime, nullable=False, index=True)
    category = Column(String(20), nullable=False)         # insurance, tax, parking, tolls, fines, wash, accessories, other
    title = Column(String(150), nullable=False)
    amount = Column(Float, nullable=False)
    notes = Column(Text, nullable=True)
    next_due_date = Column(DateTime, nullable=True)       # when it is due again: EVbro sends a notice before it


class VehicleLoanEvent(Base):
    """An early repayment of the car's loan (services/financing.py): part of the capital («amortizar», reducing the payment or the
    term) or all of it («cancelar», which ends the loan that day)."""
    __tablename__ = "vehicle_loan_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    date = Column(DateTime, nullable=False)                   # a calendar day, like the sheet's dates
    kind = Column(String(10), nullable=False)                 # partial | cancel
    amount = Column(Float, nullable=True)                     # partial: capital repaid; cancel: what was paid (empty: the capital owed then)
    fee = Column(Float, nullable=False, default=0.0, server_default="0")     # early repayment fee (€), when not a percentage
    fee_pct = Column(Float, nullable=True)                    # the fee as a % of the capital repaid (0-10); empty: `fee` in €
    reduce = Column(String(10), nullable=True)                # partial: payment | term
    created_at = Column(DateTime, default=utcnow)


class Journey(Base):
    """A named span of days (a holiday, a road trip): everything the car recorded between `start_time` and `end_time` is added up
    on demand (drives, charges, refuels, expenses, workshop visits), nothing is copied. services/journeys.py."""
    __tablename__ = "journeys"

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    name = Column(String(120), nullable=False)
    start_time = Column(DateTime, nullable=False, index=True)
    end_time = Column(DateTime, nullable=False)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utcnow)


class VehiclePart(Base):
    """A part or consumable the car carries (oil, filters, brake pads, tyres...). Private to the vehicle's owner."""
    __tablename__ = "vehicle_parts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    category = Column(String(30), nullable=False, index=True)    # key of services.parts.PART_CATEGORIES
    position = Column(String(10), nullable=True)                  # front / rear / spare, when the category has positions
    name = Column(String(150), nullable=False)
    brand = Column(String(80), nullable=True)
    reference = Column(String(120), nullable=True)                # part number
    oem_reference = Column(String(120), nullable=True)            # the car maker's own part number («Ref. fabricante»)
    spec = Column(String(120), nullable=True)                     # viscosity, tyre size, capacity...
    quantity = Column(Float, nullable=True)                       # litres, units, sets
    attrs = Column(JSON, nullable=True)                           # tyres: {"season": ..., "dot": "2324"}
    notes = Column(Text, nullable=True)
    installed_at = Column(DateTime, nullable=True)
    installed_odometer = Column(Float, nullable=True)
    source_log_id = Column(Integer, nullable=True)                # maintenance log that fitted it (no FK: the log may be deleted)
    catalog_id = Column(Integer, nullable=True)                   # entry of the shared catalogue: my proposal, or the approved one it came from


class Refuel(Base):
    """Fuel refuel: detected by the tank level going up, or added by hand."""
    __tablename__ = "refuels"
    # «this car, newest first»: most reads of the table (performance audit of 27-11-2026, B5; migration 0044)
    __table_args__ = (Index("ix_refuels_vin_timestamp", "vin", "timestamp"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    timestamp = Column(DateTime, nullable=False, index=True)
    odometer = Column(Float, nullable=True)
    fuel_before_pct = Column(Float, nullable=True)
    fuel_after_pct = Column(Float, nullable=True)
    liters = Column(Float, nullable=True)                 # estimated from tank % × capacity, or the real ones if you enter them
    price_per_liter = Column(Float, nullable=True)
    total_cost = Column(Float, nullable=True)             # None = no price yet
    station = Column(String(150), nullable=True)
    address = Column(String(255), nullable=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    notes = Column(Text, nullable=True)
    detected = Column(Boolean, default=True, nullable=False, server_default="true")    # False = added by hand
    full_tank = Column(Boolean, nullable=True)            # tank filled up? NULL = not stated (a detected one counts as full at >= 95 %)
    liters_entered = Column(Boolean, default=False, nullable=False, server_default="false")   # litres typed by the user (the ticket's), no longer the gauge's estimate
    import_batch = Column(String(32), nullable=True, index=True)      # the file import it came with, to undo it whole (services/refuel_import.py)


class GeofenceEvent(Base):
    """One entry into or exit from a geofence, with its time: the history behind the geofence alerts."""
    __tablename__ = "geofence_events"
    # «this car, newest first»: most reads of the table (performance audit of 27-11-2026, B5; migration 0044)
    __table_args__ = (Index("ix_geofence_events_vin_timestamp", "vin", "timestamp"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    geofence_id = Column(Integer, ForeignKey("geofences.id", ondelete="SET NULL"), nullable=True, index=True)
    geofence_name = Column(String(100), nullable=False)       # kept so the history survives a deleted geofence
    kind = Column(String(8), nullable=False)                  # "enter" | "exit"
    timestamp = Column(DateTime, nullable=False, index=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    battery_pct = Column(Float, nullable=True)
    odometer_km = Column(Float, nullable=True)


class AlertState(Base):
    """An alert already sent about a situation that is still going on (window left open, low fuel, a service due…). While the row
    exists the alert is not sent again; it is deleted when the situation ends, so the next time it alerts once more. Kept in the
    database so a restart does not repeat every alert in progress."""
    __tablename__ = "alert_states"
    __table_args__ = (UniqueConstraint("vin", "key", name="uq_alert_states_vin_key"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    key = Column(String(160), nullable=False)                 # "<group>:<name>": windows:fl, security:unlocked, maintenance:official:30000:due
    sent_at = Column(DateTime, default=utcnow, nullable=False)


class CatalogEntry(Base):
    """Shared catalogue of consumables and references (which oil, filters, pads, tyres... fits each model).

    A manager proposes an entry from one of their parts; it is public only once an administrator approves it. The part keeps
    `catalog_id` so the owner sees the state of their proposal. Approved entries can be exported as JSON."""
    __tablename__ = "catalog_entries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    model = Column(String(80), nullable=False, index=True)        # car model as the sheet says it (e.g. "S900 PHEV")
    make = Column(String(50), nullable=True)                      # car brand (Vehicle.brand), e.g. "Ebro"
    years = Column(String(20), nullable=True)                     # "2024-2026" or a single year, free text
    category = Column(String(30), nullable=False, index=True)     # key of services.parts.PART_CATEGORIES
    position = Column(String(10), nullable=True)
    name = Column(String(150), nullable=False)
    brand = Column(String(80), nullable=True)
    reference = Column(String(120), nullable=True)
    oem_reference = Column(String(120), nullable=True)            # the maker's part number of the first fitment
    spec = Column(String(120), nullable=True)
    quantity = Column(Float, nullable=True)
    notes = Column(Text, nullable=True)
    source = Column(String(30), nullable=False, default="manual", server_default="manual")   # manual | invoice | photo
    status = Column(String(10), nullable=False, default="pending", server_default="pending", index=True)   # pending | approved | rejected
    reject_reason = Column(String(255), nullable=True)
    proposed_by = Column(Integer, ForeignKey("app_users.id", ondelete="SET NULL"), nullable=True, index=True)
    proposed_at = Column(DateTime, default=utcnow)
    reviewed_by = Column(Integer, ForeignKey("app_users.id", ondelete="SET NULL"), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    confirmations = Column(Integer, nullable=False, default=0, server_default="0")
    # Online catalogue (services/catalog_remote.py): `remote` rows are a read-only mirror downloaded from the online server
    # (`remote_id` = its id there); a `local` proposal forwarded to that server keeps `forwarded_at`; a proposal that arrived from
    # another installation (this server being the online one) carries the note of the key it came with in `remote_note`.
    origin = Column(String(10), nullable=False, default="local", server_default="local", index=True)   # local | remote
    remote_id = Column(Integer, nullable=True)
    remote_note = Column(String(120), nullable=True)
    forwarded_at = Column(DateTime, nullable=True)


class CatalogKey(Base):
    """A key with which an EVbro installation reads a catalogue kept on another server and sends proposals to its queue (the
    «online catalogue»). Only the hash is stored. Nothing in this repository writes the table: it stays in the schema for the
    databases that already have it."""
    __tablename__ = "catalog_keys"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key_hash = Column(String(64), unique=True, index=True, nullable=False)
    note = Column(String(120), nullable=True)                 # who it is for, e.g. "Luis, home server"
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=True)              # None = does not expire (a paid key would carry a date)
    revoked = Column(Boolean, default=False, nullable=False, server_default="false")
    last_used_at = Column(DateTime, nullable=True)
    downloads = Column(Integer, nullable=False, default=0, server_default="0")
    proposals = Column(Integer, nullable=False, default=0, server_default="0")
    auto = Column(Boolean, default=False, nullable=False, server_default="false")   # obtained by the installation itself (sign-up)


class CatalogRemote(Base):
    """Where this server takes its catalogue from: its own queue (`source = own`) or an online catalogue reached with a link
    (`https://servidor#clave`, kept encrypted). One row (id 1)."""
    __tablename__ = "catalog_remote"

    id = Column(Integer, primary_key=True)
    source = Column(String(10), nullable=False, default="own", server_default="own")     # own | remote
    link = Column(EncryptedText("catalog_remote.link"), nullable=True)
    last_sync_at = Column(DateTime, nullable=True)
    last_error = Column(String(255), nullable=True)
    entries = Column(Integer, nullable=False, default=0, server_default="0")
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class CatalogFitment(Base):
    """One make/model (and years) a catalogue entry fits. A reference often serves several models: an entry has many fitments;
    the first one comes from the proposer's car and the administrator (or a confirming proposal) adds the rest."""
    __tablename__ = "catalog_fitments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    entry_id = Column(Integer, ForeignKey("catalog_entries.id", ondelete="CASCADE"), index=True, nullable=False)
    make = Column(String(50), nullable=True)
    model = Column(String(80), nullable=False, index=True)
    years = Column(String(20), nullable=True)
    oem_reference = Column(String(120), nullable=True)            # that make's own part number (Ebro's, Chery's...)


class MqttLink(Base):
    """A manager's own MQTT broker (usually the Mosquitto of their Home Assistant): their cars are published there with Home Assistant
    discovery and its command topics are obeyed (services/mqtt_hub.py). One per manager; the password is encrypted."""
    __tablename__ = "mqtt_links"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), unique=True, index=True, nullable=False)
    host = Column(String(255), nullable=False)
    port = Column(Integer, nullable=True)                      # None = 1883, or 8883 with TLS
    username = Column(String(120), nullable=True)
    password = Column(EncryptedText("mqtt_links.password"), nullable=True)
    use_tls = Column(Boolean, default=False, nullable=False, server_default="false")
    topic_prefix = Column(String(60), nullable=False, default="evbro", server_default="evbro")
    ha_discovery = Column(Boolean, default=True, nullable=False, server_default="true")
    ha_prefix = Column(String(60), nullable=False, default="homeassistant", server_default="homeassistant")
    enabled = Column(Boolean, default=True, nullable=False, server_default="true")
    # Orders that open, unlock or disarm (command_policy.PIN_REQUIRED) are only obeyed with this on; switching it on asks for the
    # PIN, and changing the broker switches it off (security audit, 27-11-2026)
    allow_open_commands = Column(Boolean, default=False, nullable=False, server_default="false")
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class TraccarLink(Base):
    """A car followed through a Traccar Server (its own GPS tracker reports there): server, API token and device.

    Traccar pushes every fix over its WebSocket (services/traccar.py); the fixes go to `gps_positions` and, depending on
    `build_trips`, either build the drives (cars without an Ebro account) or only enrich the open drive's track."""
    __tablename__ = "traccar_links"

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), unique=True, index=True, nullable=False)
    host = Column(String(255), nullable=False)                 # host name, or a full http(s) URL
    port = Column(Integer, nullable=True)                      # default 8082
    use_ssl = Column(Boolean, nullable=False, default=False, server_default="false")
    verify_ssl = Column(Boolean, nullable=False, default=True, server_default="true")
    api_token = Column(EncryptedText("traccar_links.api_token"), nullable=False)
    device_id = Column(Integer, nullable=False)                # Traccar device id
    device_name = Column(String(120), nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    build_trips = Column(Boolean, nullable=False, default=False, server_default="false")
    stop_minutes = Column(Integer, nullable=False, default=5, server_default="5")
    created_at = Column(DateTime, default=utcnow)
    last_position_at = Column(DateTime, nullable=True)
    last_latitude = Column(Float, nullable=True)
    last_longitude = Column(Float, nullable=True)
    last_error = Column(String(255), nullable=True)


class GpsPosition(Base):
    """A fix received from Traccar for a car (raw history; the drive keeps its own copy of the track)."""
    __tablename__ = "gps_positions"

    id = Column(BigIntPK, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    timestamp = Column(DateTime, nullable=False, index=True)
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    altitude = Column(Float, nullable=True)
    speed_kmh = Column(Float, nullable=True)
    course = Column(Float, nullable=True)
    accuracy_m = Column(Float, nullable=True)
    ignition = Column(Boolean, nullable=True)
    motion = Column(Boolean, nullable=True)
    battery_pct = Column(Float, nullable=True)


class AdminAudit(Base):
    """Append-only log of what the administrator did in the console (who, what, on whom, when, from where). Never secrets."""
    __tablename__ = "admin_audit"

    id = Column(Integer, primary_key=True, autoincrement=True)
    admin_id = Column(Integer, nullable=True, index=True)
    username = Column(String(64), nullable=False)
    action = Column(String(60), nullable=False, index=True)
    target = Column(String(120), nullable=True)
    detail = Column(String(255), nullable=True)
    ip = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, index=True)


class AdminMessage(Base):
    """A message the administrator sent from the console to manager accounts (maintenance windows, news). What each account
    received lives in its own `notification_logs`; this row is the administrator's record of what was sent, to whom and how far
    it got. Plain text, never HTML."""
    __tablename__ = "admin_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    created_at = Column(DateTime, nullable=False, default=utcnow, index=True)
    admin_id = Column(Integer, nullable=True)
    username = Column(String(64), nullable=False)             # the administrator who sent it
    title = Column(String(120), nullable=False)
    body = Column(Text, nullable=False)
    audience = Column(String(20), nullable=False)             # "all" managers or the "selected" ones
    targets = Column(Text, nullable=True)                     # usernames chosen, comma-separated; null for "all"
    include_members = Column(Boolean, nullable=False, default=False)
    recipients = Column(Integer, nullable=False, default=0)   # accounts that got it in their notice centre
    pushed = Column(Integer, nullable=False, default=0)       # of those, accounts where at least one channel delivered it
    silenced = Column(Integer, nullable=False, default=0)     # of those, accounts that had these messages silenced


class CloudUsage(Base):
    """What this server asked of the Ebro cloud on one day, by kind (services/cloud_usage.py): reads with data, empty and failed."""
    __tablename__ = "cloud_usage"

    day = Column(Date, primary_key=True)
    kind = Column(String(20), primary_key=True)
    count = Column(Integer, nullable=False, default=0)


class GeocodeCache(Base):
    """An answer of the outside geocoder (services/geocoder.py), kept so that a restart does not ask again for the same streets:
    per provider and rounded point, the short address («street, town»; NULL = the service said there is nothing to name there)
    and the day it was asked. Nothing of an account: no user, no car, no exact position, no time of day. Only the point as it
    was sent out, as a whole number of steps of 10^-decimals degrees (40.1235 at 4 decimals = 401235), and the public answer."""
    __tablename__ = "geocode_cache"

    provider = Column(String(255), primary_key=True)          # NOMINATIM_URL without its query (a provider's key) nor user
    decimals = Column(Integer, primary_key=True)
    lat_steps = Column(Integer, primary_key=True)
    lon_steps = Column(Integer, primary_key=True)
    address = Column(Text, nullable=True)
    fetched_on = Column(Date, nullable=False, index=True)


class AccountExitSurvey(Base):
    """What a manager answered, if anything, when deleting its own account: why it leaves and a free comment. It is the one
    thing that outlives the account, with its USERNAME (/legal says so); the administrator reads it in the console.
    No account id: the account is gone and its id means nothing."""
    __tablename__ = "account_exit_surveys"

    id = Column(Integer, primary_key=True, autoincrement=True)
    created_at = Column(DateTime, nullable=False, default=utcnow, index=True)
    username = Column(String(64), nullable=True)              # who answered (the account it had)
    reasons = Column(JSON, nullable=False, default=list)      # keys of services/exit_survey.py REASONS
    comment = Column(Text, nullable=True)                     # plain text, as typed
    account_age_days = Column(Integer, nullable=True)         # how long the account lived
    vehicles = Column(Integer, nullable=False, default=0)     # what its space had when it left
    members = Column(Integer, nullable=False, default=0)


class ShareLink(Base):
    """A link that shows where a car is to whoever has it, for a while (services/share_links.py). Only the token's hash is kept:
    the link is shown once, when it is made."""
    __tablename__ = "share_links"

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    token_hash = Column(String(64), unique=True, index=True, nullable=False)    # SHA-256 (hex) of the link's token
    created_by = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False)                               # UTC; «hasta que se pare» has a ceiling too
    until_stop = Column(Boolean, default=False, nullable=False)                 # ends with the first drive that ends after it was made
    ended_at = Column(DateTime, nullable=True)                                  # cut by hand, or the car stopped
    label = Column(String(60), nullable=True)                                   # who it is for, as the manager wrote it (only the manager sees it)


class CarTimer(Base):
    """«Avísame»: a notice some time after the car was parked or a charge began (services/car_timers.py). For the account that set it
    alone; it ends when it rings, or on its own when the car moves (parked) or the charge ends (charging)."""
    __tablename__ = "car_timers"
    __table_args__ = (Index("ix_car_timers_vin_user", "vin", "user_id"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(16), nullable=False)                    # "parked" | "charging"
    anchor_at = Column(DateTime, nullable=False)                 # UTC: when the car was parked, or the charge began
    due_at = Column(DateTime, nullable=False, index=True)        # UTC: when it rings
    created_at = Column(DateTime, default=utcnow, nullable=False)
    fired_at = Column(DateTime, nullable=True)
    cancelled_at = Column(DateTime, nullable=True)
    cancel_reason = Column(String(16), nullable=True)            # "user" | "replaced" | "moved" | "charge_ended"


class AccidentReport(Base):
    """A European accident statement («parte amistoso», services/accident_reports.py): filled in on the phone, signed by both drivers
    and kept as a PDF in the car's documents. The other driver may fill in their own side on their own phone through a short-lived
    link (`invite_*`): only the token's hash is kept, as with the shared position."""
    __tablename__ = "accident_reports"

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    created_by = Column(Integer, ForeignKey("app_users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, nullable=False)
    status = Column(String(10), default="draft", nullable=False)        # draft → signing → done
    data = Column(EncryptedJSON("accident_reports.data"), nullable=True)               # both sides: personal data of a third party
    signatures = Column(EncryptedJSON("accident_reports.signatures"), nullable=True)   # {"a"|"b": {png, at, hash, where}}
    invite_token_hash = Column(String(64), unique=True, index=True, nullable=True)      # SHA-256 (hex) of the other driver's link
    invite_created_at = Column(DateTime, nullable=True)
    invite_expires_at = Column(DateTime, nullable=True)                 # sliding: each visit of the other driver extends it, up to a ceiling
    invite_ended_at = Column(DateTime, nullable=True)                   # cancelled, or this phone took over
    other_side_ready = Column(Boolean, default=False, nullable=False)   # the other driver said their side is finished
    done_at = Column(DateTime, nullable=True)
    document_id = Column(Integer, ForeignKey("vehicle_documents.id", ondelete="SET NULL"), nullable=True)   # the signed PDF


class AccidentPhoto(Base):
    """A photo of an accident, added to the end of its PDF. Kept encrypted in the database (base64), already scaled down by the page."""
    __tablename__ = "accident_photos"

    id = Column(Integer, primary_key=True, autoincrement=True)
    report_id = Column(Integer, ForeignKey("accident_reports.id", ondelete="CASCADE"), index=True, nullable=False)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    content_type = Column(String(20), nullable=False)
    size = Column(Integer, nullable=False)
    data = Column(EncryptedText("accident_photos.data"), nullable=False)
    sha256 = Column(String(64), nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class AccidentProfile(Base):
    """«Your side» of the accident statement for a car (policyholder, driver, green card…), so a new statement starts filled in."""
    __tablename__ = "accident_profiles"

    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), primary_key=True)
    data = Column(EncryptedJSON("accident_profiles.data"), nullable=True)
    updated_at = Column(DateTime, default=utcnow, nullable=False)


class ClimateSchedule(Base):
    """Comfort on a timetable: at `time_local` on the chosen weekdays EVbro sends the orders in `actions` (`clima_on` with
    `temperature`, the steering wheel, the seats, or «calentar todo»), one after another (services/climate_schedule.py).

    Runs with the account's stored PIN (like the charge manager); `last_run_on` guarantees one send per day."""
    __tablename__ = "climate_schedules"

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    time_local = Column(String(5), nullable=False)            # "HH:MM" in the server's TIMEZONE
    days = Column(String(20), nullable=False, default="0,1,2,3,4", server_default="0,1,2,3,4")   # ISO weekdays, Monday = 0
    temperature = Column(Float, nullable=False, default=22.0, server_default="22")
    # Comma-separated command keys of climate_schedule.ACTIONS; NULL (every schedule before 2026-12-02) is the climate alone
    actions = Column(String(255), nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    label = Column(String(60), nullable=True)
    last_run_on = Column(Date, nullable=True)
    last_result = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=utcnow)
    # When its time or days last changed or it was last switched on (UTC); NULL: never since it was created
    changed_at = Column(DateTime, nullable=True)


class ChargePoint(Base):
    """Points of the charging curve (voltage, current, power over time)."""
    __tablename__ = "charge_points"

    id = Column(BigIntPK, primary_key=True, autoincrement=True)
    charging_session_id = Column(Integer, ForeignKey("charging_sessions.id", ondelete="CASCADE"), index=True, nullable=False)
    timestamp = Column(DateTime, nullable=False, index=True)

    battery_pct = Column(Float, nullable=False)
    voltage = Column(Float, nullable=True)
    current = Column(Float, nullable=True)
    power_kw = Column(Float, nullable=True)
    range_km = Column(Float, nullable=True)

    charging_session = relationship("ChargingSession", back_populates="points")


class FuelDiscount(Base):
    """A discount of a fuel brand the manager has (a card, an app): the station lists and the price of a detected refuel use the
    price it leaves (services/fuel_discounts.py). The manager's space: every car of it and every account in it."""
    __tablename__ = "fuel_discounts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), index=True, nullable=False)   # the manager's space
    brand = Column(String(60), nullable=False)          # as written; a station whose sign has these words gets it («Repsol», «BP»)
    kind = Column(String(10), nullable=False)           # "cents" (céntimos por litro) | "pct" (% of the price)
    amount = Column(Float, nullable=False)
    label = Column(String(60), nullable=True)           # where it comes from, for the manager («Tarjeta Repsol Más»)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class FuelZoneDay(Base):
    """One day of a fuel's price in a zone (province, department, district) of a country: the price history every place gets
    (services/fuel_history.py). Written once a day; a few hundred rows a day for the four countries."""
    __tablename__ = "fuel_zone_days"
    __table_args__ = (UniqueConstraint("country", "zone", "fuel", "day", name="uq_fuel_zone_days"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    country = Column(String(2), nullable=False)
    zone = Column(String(60), nullable=False)
    fuel = Column(String(10), nullable=False)          # the keys of services/fuel_stations.FUELS
    day = Column(Date, nullable=False)
    low = Column(Float, nullable=False)                # the cheapest station of the zone that day
    median = Column(Float, nullable=False)
    stations = Column(Integer, nullable=False)         # how many stations the figures come from


class FuelStationDay(Base):
    """One day of a station's price, only for the stations near where the server's cars are (services/fuel_history.py)."""
    __tablename__ = "fuel_station_days"
    __table_args__ = (UniqueConstraint("station_id", "fuel", "day", name="uq_fuel_station_days"),
                      Index("ix_fuel_station_days_station_day", "station_id", "day"))

    id = Column(BigIntPK, primary_key=True, autoincrement=True)
    station_id = Column(String(40), nullable=False)    # as services/fuel_stations names it («fr:1001»; Spain's without a prefix)
    fuel = Column(String(10), nullable=False)
    day = Column(Date, nullable=False)
    price = Column(Float, nullable=False)


class Geofence(Base):
    """Geofence to identify common places (home, work, usual charger)."""
    __tablename__ = "geofences"
    owner_id = Column(Integer, nullable=True, index=True)      # manager space the geofence belongs to

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(100), nullable=False)
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    radius_meters = Column(Float, default=100.0)

    # purpose of the geofence and notifications
    notify_enter = Column(Boolean, default=True)
    notify_exit = Column(Boolean, default=True)
    is_charging_spot = Column(Boolean, default=True)

    # tariff model: 'fixed', 'free', 'time_of_use', 'pvpc'
    cost_mode = Column(String(30), default="fixed")

    # fixed tariff (€/kWh)
    cost_per_kwh = Column(Float, default=0.15)

    # time-of-use periods (off-peak / mid-peak / peak - Spanish 2.0TD tariff)
    cost_valle = Column(Float, default=0.08)
    cost_llano = Column(Float, default=0.14)
    cost_punta = Column(Float, default=0.22)

    # dynamic PVPC tariff (Red Eléctrica de España / ESIOS)
    pvpc_zone = Column(String(30), default="Peninsula")  # Peninsula, Canarias, Baleares, Ceuta, Melilla
    cost_margin = Column(Float, default=0.0)             # extra margin / tolls in €/kWh
    cost_fallback = Column(Float, default=0.15)          # fallback price if the external API does not answer

    created_at = Column(DateTime, default=utcnow)


class CommandAudit(Base):
    """Audit log of commands run on the vehicle."""
    __tablename__ = "command_audit"

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    timestamp = Column(DateTime, default=utcnow, nullable=False)

    command = Column(String(50), nullable=False)
    params = Column(JSON, nullable=True)
    success = Column(Boolean, default=False)
    code = Column(String(20), nullable=True)
    message = Column(Text, nullable=True)
    client_ip = Column(String(50), nullable=True)
    actor = Column(String(150), nullable=True)            # username of the account that sent it (None: a schedule, MQTT, or an old row)
    # What the CAR answered after trying to run it, when its confirmation arrived over the car channel (`success`, `code` and
    # `message` are only the cloud accepting the order). None: no confirmation seen (channel stopped, or the car never answered)
    car_result = Column(Text, nullable=True)
    car_result_at = Column(DateTime, nullable=True)

    vehicle = relationship("Vehicle", back_populates="commands")


class MaintenanceItem(Base):
    """Periodic maintenance component or service."""
    __tablename__ = "maintenance_items"

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    name = Column(String(100), nullable=False)
    category = Column(String(50), default="General")  # engine, tyres, brakes, filters, ITV...

    last_service_date = Column(DateTime, nullable=True)
    last_service_odometer = Column(Float, nullable=True)

    interval_km = Column(Float, nullable=True)        # Ej. 15000 km
    interval_months = Column(Integer, nullable=True)   # e.g. 12 months

    next_due_odometer = Column(Float, nullable=True)
    next_due_date = Column(DateTime, nullable=True)

    notes = Column(Text, nullable=True)
    # custom = the user's own task; official = 'container' for the official service records (not listed as a task)
    origin = Column(String(12), default="custom", nullable=False, server_default="custom")
    created_at = Column(DateTime, default=utcnow)

    vehicle = relationship("Vehicle", back_populates="maintenance_items")
    logs = relationship("MaintenanceLog", back_populates="item", cascade="all, delete-orphan", order_by="desc(MaintenanceLog.service_date)")


class AppSetting(Base):
    """Application settings as key/value pairs (e.g. how many days the history is kept)."""
    __tablename__ = "app_settings"

    key = Column(String(64), primary_key=True)
    value = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class MaintenancePlan(Base):
    """Maintenance plan of a car: EBRO's official one or a custom one (see services/maintenance_official.py)."""
    __tablename__ = "maintenance_plans"

    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), primary_key=True)
    mode = Column(String(12), default="official", nullable=False)          # official | custom
    # starting point of the official plan (steps are 15,000 km / 12 months from delivery)
    baseline_date = Column(DateTime, nullable=True)                         # delivery / registration date
    baseline_odometer = Column(Float, default=0.0, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class MaintenanceAdvice(Base):
    """What the owner answered to one of EVbro's maintenance recommendations for a car (services/maintenance_advice.py): when it
    was last looked at, until when it is postponed and whether it is switched off. No row = never answered."""
    __tablename__ = "maintenance_advice"

    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), primary_key=True)
    key = Column(String(30), primary_key=True)                             # brakes, fuel_age, tyre_rotation, tyre_age, battery_12v, wipers
    checked_at = Column(DateTime, nullable=True)                           # «Revisado, está bien» or the intervention recorded for it
    checked_odometer = Column(Float, nullable=True)
    snooze_until = Column(DateTime, nullable=True)                         # «Recuérdamelo más adelante»
    snooze_odometer = Column(Float, nullable=True)
    enabled = Column(Boolean, default=True, nullable=False, server_default="true")


class MaintenanceLog(Base):
    """History of services and interventions done."""
    __tablename__ = "maintenance_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    item_id = Column(Integer, ForeignKey("maintenance_items.id", ondelete="CASCADE"), index=True, nullable=False)
    service_date = Column(DateTime, default=utcnow, nullable=False)
    odometer = Column(Float, nullable=False)
    cost = Column(Float, default=0.0)
    workshop = Column(String(150), nullable=True)
    notes = Column(Text, nullable=True)
    # official plan step it belongs to (15000, 30000…); None = intervention of an own task
    revision_km = Column(Integer, nullable=True)
    # what was done, for one-off interventions («Pastillas de freno»); the others show the task name
    title = Column(String(150), nullable=True)
    category = Column(String(50), nullable=True)           # category of the one-off intervention (brakes, tyres…)
    parts_used = Column(JSON, nullable=True)               # parts fitted in this intervention (services.parts.PartIn dumps)

    # attached invoice or receipt (PDF, JPG, PNG, WEBP)
    invoice_filename = Column(String(255), nullable=True)
    invoice_original_name = Column(String(255), nullable=True)
    invoice_content_type = Column(String(100), nullable=True)
    invoice_filesize = Column(Integer, nullable=True)

    item = relationship("MaintenanceItem", back_populates="logs")


class EbroAccount(Base):
    """Official Ebro/Chery account connected to the platform from the web interface."""
    __tablename__ = "ebro_accounts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    # The phone is encrypted like the password (since 30-11-2026, migration 0052; legal audit P-17). It is found and kept unique by
    # `phone_index`, a blind index of area code + number (`phone_index_of`) that the ORM fills in whenever either changes
    phone = Column(EncryptedText("ebro_accounts.phone"), nullable=False)
    phone_index = Column(String(64), unique=True, index=True, nullable=True)
    user_id = Column(Integer, nullable=True, index=True)       # the manager that connected it (owner of the cars it discovers)
    # secrets: encrypted in the DB (see db/types.py and security/crypto.py)
    password = Column(EncryptedText("ebro_accounts.password"), nullable=False)
    pin = Column(EncryptedText("ebro_accounts.pin"), nullable=True)
    area_code = Column(String(8), default="34")
    is_active = Column(Boolean, default=True)
    token_data = Column(EncryptedJSON("ebro_accounts.token_data"), nullable=True)
    # When the session in `token_data` was obtained or last renewed (naive UTC): the age the live file gets back when it is rebuilt
    # from here at start-up (services/ebro_sessions.py). None = not known (before 0052): `last_login` stands in for it
    token_saved_at = Column(DateTime, nullable=True)
    last_login = Column(DateTime, default=utcnow)
    created_at = Column(DateTime, default=utcnow)
    # The brand of the Chery platform the account belongs to (core/brands.py): which cloud, tenant and signing secrets its cars use
    # (services/cloud_brand.py). Every account is "ebro" until other brands are enabled (EXTRA_BRANDS_ENABLED; migration 0063)
    brand = Column(String(32), nullable=False, default="ebro", server_default="ebro")
    # What the account signs in to its cloud with (migration 0064): "phone" (every Ebro account: `phone` + `area_code`) or "email"
    # (brands whose app also signs in by e-mail, core/brands.py `login_types`). An e-mail account keeps `phone` empty, its
    # `area_code` (the cloud wants the country calling code even then) and its e-mail encrypted, found by `email_index`, a blind
    # index of the e-mail in lower case (`email_index_of`) that the ORM keeps like `phone_index`.
    login_type = Column(String(8), nullable=False, default="phone", server_default="phone")
    email = Column(EncryptedText("ebro_accounts.email"), nullable=True)
    email_index = Column(String(64), unique=True, index=True, nullable=True)
    # The channel and country this account's cloud gave in its `defaultEnv` when the account was connected (migration 0065), for a
    # brand whose record leaves them to the cloud (core/brands.py `needs_default_env`: Chery). Empty for Ebro and Omoda/Jaecoo,
    # whose records hold them (services/cloud_brand.py `account_env`). Short numbers, not secrets.
    channel_id = Column(String(8), nullable=True)
    country_id = Column(String(8), nullable=True)

    @validates("brand")
    def _check_brand(self, _key, value):
        from app.services.cloud_brand import check  # here: the services import the models

        return check(value)

    @property
    def login_id(self) -> str:
        """What the account signs in with: its e-mail or its phone number (without the area code)."""
        return (self.email or "") if self.login_type == "email" else (self.phone or "")


PHONE_INDEX_CONTEXT = "ebro_accounts.phone"
DEFAULT_AREA_CODE = "34"


def normalized_phone(area_code, phone) -> str:
    """«<area code>:<number>», digits only: what the blind index of an Ebro account's phone is computed on. The area code is the
    one stored with the account (34 when it has none, as the rest of the code reads it), without «+» or leading zeros."""
    area = "".join(ch for ch in str(area_code or "") if ch.isdigit()).lstrip("0") or DEFAULT_AREA_CODE
    number = "".join(ch for ch in str(phone or "") if ch.isdigit())
    return f"{area}:{number}"


def phone_index_of(area_code, phone, key: bytes | None = None) -> str:
    """The blind index of an Ebro account's phone: how an account is looked up by its phone without the phone in clear."""
    return crypto.blind_index(normalized_phone(area_code, phone), PHONE_INDEX_CONTEXT, key=key)


EMAIL_INDEX_CONTEXT = "ebro_accounts.email"


def normalized_email(email) -> str:
    """The e-mail an account's blind index is computed on: trimmed and in lower case."""
    return str(email or "").strip().lower()


def email_index_of(email, key: bytes | None = None) -> str:
    """The blind index of an account's e-mail (accounts that sign in by e-mail), like `phone_index_of` for the phone."""
    return crypto.blind_index(normalized_email(email), EMAIL_INDEX_CONTEXT, key=key)


@event.listens_for(EbroAccount, "before_insert")
@event.listens_for(EbroAccount, "before_update")
def _keep_phone_index(_mapper, _connection, account: EbroAccount) -> None:
    state = sa_inspect(account)
    changed = state.attrs.phone.history.has_changes() or state.attrs.area_code.history.has_changes()
    if account.phone and (changed or not account.phone_index):
        account.phone_index = phone_index_of(account.area_code, account.phone)
    if state.attrs.email.history.has_changes() or (account.email and not account.email_index):
        account.email_index = email_index_of(account.email) if account.email else None


class AppUser(Base):
    """User who can log in to EVbro (not to be confused with the Ebro/Chery account)."""
    __tablename__ = "app_users"
    # The same person may have an administrator account and a manager account, even with the same username: they are different
    # accounts that live behind different doors (the admin console and the app), so the name only has to be unique per kind.
    __table_args__ = (UniqueConstraint("username", "is_admin", name="uq_app_users_username_kind"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(64), index=True, nullable=False)
    email = Column(String(254), index=True, nullable=True)    # optional, set by the account itself: only for the password-reset links
    is_admin = Column(Boolean, default=False, nullable=False, server_default="false")     # mirrors role == "admin"; used by the unique name
    password_hash = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=utcnow)
    last_login = Column(DateTime, nullable=True)
    # "admin" (runs the server from the admin console; owns nothing) | "manager" (owns cars, creates member accounts) | "member"
    role = Column(String(10), default="member", nullable=False, server_default="member")
    parent_id = Column(Integer, nullable=True)                 # manager that created this member account (None for admin/manager)
    is_active = Column(Boolean, default=True, nullable=False, server_default="true")    # False = cannot sign in (sessions are revoked)
    read_only = Column(Boolean, default=False, nullable=False, server_default="false") # never writes, whatever level a car grants
    expires_at = Column(DateTime, nullable=True)               # after this the account cannot sign in (None = never)
    vehicle_limit = Column(Integer, default=0, nullable=False, server_default="0")      # managers: cars they may own (-1 unlimited, 0 none)
    member_limit = Column(Integer, default=0, nullable=False, server_default="0")       # managers: member accounts they may create
    storage_limit_mb = Column(Integer, nullable=True)          # managers: MB of files of their cars (-1 unlimited, 0 none, None = server default)
    privacy_accepted_at = Column(DateTime, nullable=True)   # when the account accepted (registration) or acknowledged (in the app) the privacy notice
    # Which text: services/legal_notice.LEGAL_VERSION at that moment. None = never accepted (a manager created by the administrator, a
    # member, or before 29-11-2026); a different one = asked again at the next sign-in (legal audit P-2, migration 0049)
    privacy_version = Column(String(20), nullable=True)
    # A member account saw the screen that says whose account it is and what is recorded of the car it uses (legal audit P-3)
    shared_notice_at = Column(DateTime, nullable=True)
    # When orders ask for the PIN (services/command_policy.py): open = only those that open or unlock the car (default), always = every
    # order, never = none while a PIN is saved (the manager's explicit choice; see docs/security.md)
    pin_policy = Column(String(10), nullable=False, default="open", server_default="open")
    invited_by = Column(Integer, nullable=True)                                          # the administrator whose single-use code created the account, if any
    language = Column(String(5), nullable=False, default="es", server_default="es")       # es | en | pt (app.i18n): texts of the app and of the notices
    # IANA time zone of a manager account («Atlantic/Canary»): the local clock of its cars' months, days, tariff hours and schedules
    # (services/zones.py). None = the server's (`TIMEZONE`). A member account uses its manager's; its own column is never read.
    timezone = Column(String(64), nullable=True)
    home_layout = Column(JSON, nullable=True)       # {"widgets": [keys in order]}: the widgets shown on Inicio (None = the default ones)
    notifications_seen_at = Column(DateTime, nullable=True)   # last time the account opened its notification centre: newer notices are unread
    # Preview features the administrator turned on for this manager account (app/previews.py; names from PREVIEWS). A member account
    # has its manager's: its own column is never read. Empty for everybody until the administrator sets it.
    previews = Column(JSON, nullable=False, default=list, server_default="[]")


class Invite(Base):
    """A single-use code created by the administrator, with the limits of the manager account made with it. Only the hash of the
    code is stored. Nothing in this repository writes the table: it stays in the schema for the databases that already have it."""
    __tablename__ = "invites"

    id = Column(Integer, primary_key=True, autoincrement=True)
    token_hash = Column(String(64), unique=True, index=True, nullable=False)
    note = Column(String(120), nullable=True)                 # who it is for, e.g. "Maria (beta)"
    created_by = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    vehicle_limit = Column(Integer, nullable=True)            # limits the new manager starts with (None = server defaults)
    member_limit = Column(Integer, nullable=True)
    storage_limit_mb = Column(Integer, nullable=True)         # None = the server default
    used_at = Column(DateTime, nullable=True)
    used_by = Column(Integer, nullable=True)
    revoked = Column(Boolean, default=False, nullable=False, server_default="false")


class DeviceAccess(Base):
    """Access of an account to a car it does not own: `view` < `edit` < `control`. The owner is `Vehicle.owner_id`.

    Links never cross manager spaces: a member can only be linked to cars of the manager that created it."""
    __tablename__ = "device_access"
    __table_args__ = (UniqueConstraint("user_id", "vin", name="uq_device_access_user_vin"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), index=True, nullable=False)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    level = Column(String(20), nullable=False)                 # view | edit | view_control | control (routes_members.LINK_LEVELS)
    granted_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=utcnow)


class AuthSession(Base):
    """Session opened in a browser. The DB only stores the hash of the cookie token."""
    __tablename__ = "auth_sessions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), index=True, nullable=False)
    token_hash = Column(String(64), unique=True, index=True, nullable=False)
    created_at = Column(DateTime, default=utcnow)
    last_seen = Column(DateTime, default=utcnow)
    expires_at = Column(DateTime, nullable=False, index=True)
    ip = Column(String(64), nullable=True)
    user_agent = Column(String(255), nullable=True)


class PasswordReset(Base):
    """A «¿Olvidaste la contraseña?» link sent by e-mail: single use, short-lived. Only the hash of its token is stored."""
    __tablename__ = "password_resets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), index=True, nullable=False)
    token_hash = Column(String(64), unique=True, index=True, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    ip = Column(String(64), nullable=True)


class ChargePlan(Base):
    """Charge control of a vehicle (everything is done through the car's charge schedule; see services/charge_manager.py)."""
    __tablename__ = "charge_plans"

    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), primary_key=True)
    target_pct = Column(Integer, default=100, nullable=False)        # 100 = no limit
    mode = Column(String(12), default="free", nullable=False)        # free | scheduled | hold
    hold_reason = Column(String(12), nullable=True)                  # user | target
    hold_start_utc = Column(Integer, nullable=True)                  # UTC minute of the day when the pause window would open
    sched_enabled = Column(Boolean, default=False, nullable=False)
    sched_start_min = Column(Integer, nullable=True)                 # local wall clock
    sched_duration_min = Column(Integer, nullable=True)
    # «Batería a una hora» (services/charge_ready.py): the schedule above is worked out from these. Active while `sched_enabled`
    # and `ready_by_min` is set; an ordinary schedule clears `ready_by_min` and keeps the other two to fill the form again
    ready_by_min = Column(Integer, nullable=True)                    # local minute the car must be ready by
    ready_pct = Column(Integer, nullable=True)                       # battery wanted by then
    ready_power_kw = Column(Float, nullable=True)                    # charging power the window is worked out with
    # True: the power is the slowest of the car's last charges where it is, looked up again each time it is plugged in (and kept in
    # `ready_power_kw`); False: the power the user typed (11-12-2026)
    ready_power_auto = Column(Boolean, default=True, nullable=False, server_default="true")
    last_action = Column(String(30), nullable=True)
    last_action_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class NotificationConfig(Base):
    """Notification channels and alerts settings (Android, iOS, Web)."""
    __tablename__ = "notification_configs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, nullable=True, unique=True, index=True)       # one configuration per account: what *this* account wants to receive
    # channels
    telegram_enabled = Column(Boolean, default=False)
    telegram_bot_token = Column(EncryptedText("notification_configs.telegram_bot_token"), nullable=True)
    telegram_chat_id = Column(String(100), nullable=True)

    pushover_enabled = Column(Boolean, default=False)
    pushover_user_key = Column(EncryptedText("notification_configs.pushover_user_key"), nullable=True)
    pushover_api_token = Column(EncryptedText("notification_configs.pushover_api_token"), nullable=True)

    webhook_enabled = Column(Boolean, default=False)
    webhook_url = Column(EncryptedText("notification_configs.webhook_url"), nullable=True)  # usually carries a token in the URL

    # event triggers
    notify_geofence_enter = Column(Boolean, default=True)
    notify_geofence_exit = Column(Boolean, default=True)
    notify_fuel_low = Column(Boolean, default=True)
    notify_vehicle_faults = Column(Boolean, default=True)
    notify_windows_open = Column(Boolean, default=True)
    notify_maintenance_due = Column(Boolean, default=True)
    notify_charge_started = Column(Boolean, default=True)
    notify_charge_completed = Column(Boolean, default=True)
    notify_charge_interrupted = Column(Boolean, default=True)
    notify_charge_progress = Column(Boolean, default=True)    # Web Push only: one notice that fills up while charging (0060)
    notify_tyre_pressure = Column(Boolean, default=True)
    notify_renewals = Column(Boolean, default=True)       # due dates: insurance renewal and dated expenses
    notify_security_alerts = Column(Boolean, default=True)
    notify_low_battery = Column(Boolean, default=True)
    notify_month_review = Column(Boolean, default=True)   # «Tu mes» is ready: on the 1st, the month before (0075)
    # The notices of the category `admin_message` (QUIET_FLAG in services/notification_service.py). Off = SILENCED, not dropped:
    # the notice is still kept in the account's notice centre, but nothing is sent through its channels.
    notify_admin_messages = Column(Boolean, default=True)

    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class PushSubscription(Base):
    """Device (browser or PWA) subscribed to Web Push. On Android, Chrome delivers through Google FCM.

    The subscription (endpoint + keys) allows encrypting and sending notices to that device, so it is
    stored encrypted; `endpoint_hash` only serves to find it and avoid duplicates.
    """
    __tablename__ = "push_subscriptions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    endpoint_hash = Column(String(64), unique=True, index=True, nullable=False)
    user_id = Column(Integer, nullable=True, index=True)
    subscription = Column(EncryptedJSON("push_subscriptions.subscription"), nullable=False)
    label = Column(String(120), nullable=True)           # «Chrome en Android», to recognise it in the list
    created_at = Column(DateTime, default=utcnow)
    last_success = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=True)


class NotificationLog(Base):
    """History of notifications sent to Android, iOS and Web."""
    __tablename__ = "notification_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, nullable=True, index=True)       # the account it was sent to
    timestamp = Column(DateTime, default=utcnow, index=True)
    category = Column(String(50), nullable=False)   # geofence, maintenance, charging, security, test
    title = Column(String(255), nullable=False)
    message = Column(Text, nullable=False)
    channel = Column(String(50), nullable=False)    # telegram, webpush, pushover, webhook; `app` = only kept in the history (no channel)
    success = Column(Boolean, default=True)
    error = Column(Text, nullable=True)




class VehicleDocument(Base):
    """A file kept with the car: purchase invoice, insurance policy documents, registration certificate, technical sheet...

    The file lives in `DATA_DIR/vehicle_documents/` under a random name (`filename`); the name the user uploaded is only shown."""
    __tablename__ = "vehicle_documents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    vin = Column(String(32), ForeignKey("vehicles.vin", ondelete="CASCADE"), index=True, nullable=False)
    kind = Column(String(30), nullable=False, index=True)       # purchase_invoice, insurance_policy, registration, technical_sheet, other
    title = Column(String(120), nullable=True)                  # «Condiciones particulares»
    filename = Column(String(80), nullable=False, unique=True)  # stored name (random), never the client's
    original_name = Column(String(200), nullable=False)
    content_type = Column(String(40), nullable=False)
    size = Column(Integer, nullable=False)
    uploaded_at = Column(DateTime, default=utcnow, nullable=False)
    uploaded_by = Column(Integer, ForeignKey("app_users.id", ondelete="SET NULL"), nullable=True)


class PasskeyCredential(Base):
    """A passkey (WebAuthn credential) that lets an app account sign in with the phone's fingerprint, face or screen lock.

    Only the public key is stored: the fingerprint and the private key never leave the device. Admin accounts never get one.
    """
    __tablename__ = "passkey_credentials"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), index=True, nullable=False)
    credential_id = Column(String(1400), unique=True, index=True, nullable=False)   # base64url, as the browser sends it
    public_key = Column(LargeBinary, nullable=False)                               # COSE public key
    sign_count = Column(BigInteger, default=0, nullable=False)                     # clone detection (0 = the authenticator does not count)
    transports = Column(JSON, nullable=True)                                       # ["internal", "hybrid"...]: hints for the browser
    label = Column(String(120), nullable=True)                                     # «Chrome en Android», to recognise it in the list
    created_at = Column(DateTime, default=utcnow)
    last_used_at = Column(DateTime, nullable=True)


# ───────────────────────── telemetry (services/usage_reports.py, docs/telemetry.md) ─────────────────────────
class TelemetryLocalError(Base):
    """An error or warning of THIS installation waiting for the next report, grouped by fingerprint (type + where it happened).

    Only filled while the administrator has turned the reports on. Carries no personal data: the message is scrubbed (numbers,
    VINs, e-mails, addresses, tokens) before it is stored. Rows are deleted once a report carrying them is accepted."""
    __tablename__ = "telemetry_local_errors"

    fingerprint = Column(String(64), primary_key=True)
    kind = Column(String(10), nullable=False)                 # server | web
    level = Column(String(10), nullable=False)                # warning | error
    error_type = Column(String(120), nullable=True)           # exception class, or the logger name for a plain log line
    message = Column(Text, nullable=True)                     # scrubbed
    location = Column(String(240), nullable=True)             # file:line:function of EVbro's own code
    frames = Column(JSON, nullable=True)                      # ["app/services/poller.py:310 poll_vehicle", ...]
    count = Column(Integer, default=0, nullable=False)
    first_seen = Column(DateTime, default=utcnow, nullable=False)
    last_seen = Column(DateTime, default=utcnow, nullable=False)


class TelemetryInstall(Base):
    """Where anonymous reports are received: one row per anonymous installation id, with its latest report. Nothing in this
    repository writes it (services/usage_reports.py only sends): the table stays in the schema for the databases that have it."""
    __tablename__ = "telemetry_installs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    install_id = Column(String(40), unique=True, index=True, nullable=False)
    first_seen = Column(DateTime, default=utcnow, nullable=False)
    last_seen = Column(DateTime, default=utcnow, nullable=False)
    version = Column(String(40), nullable=True)
    commit = Column(String(40), nullable=True)
    reports = Column(Integer, default=0, nullable=False)
    report = Column(JSON, nullable=True)                      # the latest report without its error list


class TelemetryErrorGroup(Base):
    """Receiver side: one error, whatever installation reported it (same fingerprint = same place in the code)."""
    __tablename__ = "telemetry_error_groups"

    id = Column(Integer, primary_key=True, autoincrement=True)
    fingerprint = Column(String(64), unique=True, index=True, nullable=False)
    kind = Column(String(10), nullable=False)
    level = Column(String(10), nullable=False)
    error_type = Column(String(120), nullable=True)
    message = Column(Text, nullable=True)
    location = Column(String(240), nullable=True)
    frames = Column(JSON, nullable=True)
    total_count = Column(BigInteger, default=0, nullable=False)
    versions = Column(JSON, nullable=True)                    # the last versions that reported it
    first_seen = Column(DateTime, default=utcnow, nullable=False)
    last_seen = Column(DateTime, default=utcnow, nullable=False)
    resolved_at = Column(DateTime, nullable=True)             # marked as fixed in the console; reopened if it comes back


class TelemetryErrorHit(Base):
    """Receiver side: how often one installation reported one error group (to count the installations it affects)."""
    __tablename__ = "telemetry_error_hits"
    __table_args__ = (UniqueConstraint("group_id", "install_id", name="uq_telemetry_hit"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(Integer, ForeignKey("telemetry_error_groups.id", ondelete="CASCADE"), index=True, nullable=False)
    install_id = Column(String(40), index=True, nullable=False)
    count = Column(BigInteger, default=0, nullable=False)
    version = Column(String(40), nullable=True)
    last_seen = Column(DateTime, default=utcnow, nullable=False)
