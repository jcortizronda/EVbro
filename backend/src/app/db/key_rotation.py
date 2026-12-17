"""Rotates the server's encryption key: every encrypted column and every encrypted uploaded file, re-encrypted with a new key in one go.

Run inside the app's image with the app STOPPED (it keeps rewriting the Ebro sessions, which are encrypted columns). The usual way is
`deploy/rotate-key.sh`, which stops the app, takes and checks a backup, runs this and writes the new key to `.env`
(docs/incidencias.md, «Rotar la clave de cifrado»). By hand:

    NEW_ENCRYPTION_KEY=… python -m app.db.key_rotation                            # dry run: what would change; writes nothing
    NEW_ENCRYPTION_KEY=… python -m app.db.key_rotation --apply --backup-checked   # rotate
    python -m app.db.key_rotation --verify                                        # with the key configured now: does all decrypt?
    python -m app.db.key_rotation --retire-key-file                               # after it: rename a DATA_DIR/secret.key with the old key

The old key is the configured one (`ENCRYPTION_KEY`, or `DATA_DIR/secret.key` without it); the new one comes only from the environment
variable `NEW_ENCRYPTION_KEY`, never from the command line (it would stay in the shell history and in `ps`). Each value is classified
with both keys:

    old         opens with the configured key: re-encrypted with the new one
    new         already opens with the new key (a run that stopped half-way): left alone
    plain       legacy plain text (the start-up migrations encrypt it with whatever key is configured then): left alone
    unreadable  neither key opens it: the run refuses, unless --skip-unreadable (then it is left exactly as it is)

The order lets a run that stops anywhere be finished by running the same command again with the same two keys:

    1. every file is re-encrypted into a temporary file beside it and read back with the new key (nothing replaced yet);
    2. every column in ONE transaction, read back with the new key before the commit;
    3. the temporary files are renamed over the originals (each rename is atomic).

A failure in 1 or 2 changes nothing. A failure in 3 leaves some files with the old key and the rest with the new one, and the columns
already with the new one: run it again with the same keys, and do not start the app in between.

What it covers: every EncryptedText/EncryptedJSON column of the models, found by itself (a new encrypted column needs nothing here),
every blind index listed in BLIND_INDEXES (an HMAC whose key derives from the encryption key, so it is recomputed with the new one in
the same transaction as the columns; today the phone of the Ebro accounts) and every kind of encrypted file listed in ENCRYPTED_FILES
(today the three upload folders). The Ebro sessions need no file here: their live files are in memory, in clear, and are rebuilt at
start-up from `ebro_accounts.token_data`, an encrypted column (services/session_store.py).

A server that ran on `DATA_DIR/secret.key` keeps that file, with the OLD key, after the rotation writes ENCRYPTION_KEY: if that line of
.env were ever lost, the app would go back to the old key without a word. `--retire-key-file` (run by rotate-key.sh after a good
--verify) renames it to `secret.key.retired-<time>`, and crypto refuses to create a new key file beside a retired one.

Exit codes: 0 done (or a dry run with nothing wrong); 2 refused, nothing changed; 1 stopped after changing something, or without
knowing whether the columns changed (the database did not confirm their COMMIT: until 01-12-2026 that came out as 2, «nothing
changed», and rotate-key.sh then forgot the new key). `--untouched` only answers a question for rotate-key.sh, with the same two
keys: is anything encrypted with the new one yet? 0 nothing, 3 something; it changes nothing.
What the operator reads is in Spanish, like the guide it goes with; this module is not under services/ or api/, so the web dictionaries
do not collect it (tools/i18n_extract.py).
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import text

from app.config import get_data_dir, settings
from app.db.secrets_migration import BLIND_INDEXES, BlindIndex, encrypted_columns
from app.security import crypto
from app.services import uploads

NEW_KEY_ENV = "NEW_ENCRYPTION_KEY"
TEMP_PREFIX = ".tmp-rotate-"                  # starts with "." like every unfinished write: listings of the upload folders skip it
# What a line of .env can hold without quotes or surprises (Compose syntax: a space before # starts a comment, quotes are eaten)
KEY_CHARS = re.compile(r"^[A-Za-z0-9+/=_.-]+$")
MAX_KEY_CHARS = 256

OK, REFUSED, HALF_WAY = 0, 2, 1
TOUCHED = 3                                   # --untouched: something is already encrypted with the new key


class Refused(Exception):
    """The run stops before changing anything."""


class CommitUnknown(Exception):
    """The COMMIT of the columns failed (a connection lost while confirming): the database may or may not have applied it."""


@dataclass
class Tally:
    """How many values of one column (or files of one folder) are in each state."""
    counts: Counter = field(default_factory=Counter)
    unreadable: List[str] = field(default_factory=list)      # ids of the rows (or file names) neither key opens


@dataclass
class Report:
    columns: Dict[str, Tally] = field(default_factory=dict)
    files: Dict[str, Tally] = field(default_factory=dict)
    indexes: Dict[str, Tally] = field(default_factory=dict)          # blind indexes (--verify): "ok" with the configured key, or "stale"

    def total(self, state: str) -> int:
        return sum(t.counts[state] for t in [*self.columns.values(), *self.files.values()])


# ───────────────────────── keys ─────────────────────────
def configured_key() -> Tuple[bytes, str]:
    """The key in use now and where it comes from. Refuses instead of letting crypto create a new key file on a server that has none."""
    env = (settings.ENCRYPTION_KEY or "").strip()
    if env:
        return crypto.get_key(), "ENCRYPTION_KEY"
    path = os.path.join(get_data_dir(), crypto.KEY_FILENAME)
    if not os.path.isfile(path):
        raise Refused(f"No hay ninguna clave configurada: ni ENCRYPTION_KEY ni {path}. ¿Es la carpeta de datos de este servidor?")
    return crypto.get_key(), f"{crypto.KEY_FILENAME} del volumen de datos"


def new_key_from_env(old_key: bytes, required: bool) -> Optional[bytes]:
    master = (os.environ.get(NEW_KEY_ENV) or "").strip()
    if not master:
        if required:
            raise Refused(f"Falta la clave nueva: ponla en la variable de entorno {NEW_KEY_ENV} (genera una con: openssl rand -base64 32).")
        return None
    if len(master) < crypto.MIN_KEY_CHARS or len(master) > MAX_KEY_CHARS:
        raise Refused(f"La clave nueva debe tener entre {crypto.MIN_KEY_CHARS} y {MAX_KEY_CHARS} caracteres (openssl rand -base64 32).")
    if not KEY_CHARS.match(master):
        raise Refused("La clave nueva solo puede llevar letras, números y + / = _ . - (es lo que da openssl rand -base64 32).")
    key = crypto.derive_key(master)
    if key == old_key:
        raise Refused("La clave nueva es la misma que la que está en uso.")
    return key


def retire_key_file(now: Optional[datetime] = None) -> str:
    """After a rotation that wrote ENCRYPTION_KEY: a DATA_DIR/secret.key left on the volume holds the OLD key. It is renamed (not
    deleted: the way back of the rotation may still need it, and every older copy of the volume has it anyway)."""
    path = os.path.join(get_data_dir(), crypto.KEY_FILENAME)
    if not os.path.isfile(path):
        return f"No hay {crypto.KEY_FILENAME} en el volumen de datos: nada que retirar."
    env = (settings.ENCRYPTION_KEY or "").strip()
    if not env:
        raise Refused(f"Sin ENCRYPTION_KEY, {crypto.KEY_FILENAME} es la clave en uso: no se retira.")
    with open(path, encoding="utf-8") as fh:
        value = fh.read().strip()
    if value and crypto.derive_key(value) == crypto.derive_key(env):
        return f"{crypto.KEY_FILENAME} lleva la misma clave que ENCRYPTION_KEY: se deja."
    target = f"{path}{crypto.RETIRED_KEY_SUFFIX}{(now or datetime.now()).strftime('%Y%m%d-%H%M%S')}"
    os.replace(path, target)
    name = os.path.basename(target)
    return (f"{crypto.KEY_FILENAME} (la clave VIEJA) se ha retirado del uso como {name}. Cuando ya no vayas a volver atrás, bórralo: "
            f"docker compose exec -u app app rm /app/data/{name}")


# ───────────────────────── classifying ─────────────────────────
def classify_value(raw, context: str, old_key: bytes, new_key: Optional[bytes]) -> Tuple[str, Optional[str]]:
    """(state, plain text when the old key opens it) of one stored column value."""
    if not isinstance(raw, str) or not crypto.is_encrypted(raw):
        return "plain", None
    try:
        return "old", crypto.decrypt(raw, context, key=old_key)
    except crypto.DecryptionError:
        pass
    if new_key is not None:                    # never `key=None`: crypto.decrypt would fall back to the configured key
        try:
            crypto.decrypt(raw, context, key=new_key)
            return "new", None
        except crypto.DecryptionError:
            pass
    return "unreadable", None


# ───────────────────────── blind indexes ─────────────────────────
def plain_with_either(raw, context: str, old_key: bytes, new_key: Optional[bytes]) -> Optional[str]:
    """The plain text of a stored value whichever key it is under (or none: legacy plain text); None when neither key opens it."""
    state, plain = classify_value(raw, context, old_key, new_key)
    if state == "plain":
        return raw if isinstance(raw, str) else None
    if state == "new":
        return crypto.decrypt(raw, context, key=new_key)
    return plain


async def _index_rows(conn, index: BlindIndex):
    return (await conn.execute(text(f'SELECT "{index.pk}", "{index.value}", "{index.extra}", "{index.column}" FROM "{index.table}" '
                                    f'WHERE "{index.value}" IS NOT NULL'))).all()


async def survey_indexes(conn, key: bytes, report: Report) -> None:
    """How many blind indexes match their value with `key` ("ok") and how many do not ("stale"). Reads only."""
    for index in BLIND_INDEXES:
        tally = report.indexes.setdefault(index.label, Tally())
        for pk_value, raw, extra, stored in await _index_rows(conn, index):
            plain = plain_with_either(raw, index.context, key, None)
            if plain is None:
                continue                                    # the column itself is counted as unreadable
            ok = stored == index.compute(plain, extra, key)
            tally.counts["ok" if ok else "stale"] += 1
            if not ok:
                tally.unreadable.append(str(pk_value))


async def recompute_indexes(conn, old_key: bytes, new_key: bytes, skip_unreadable: bool) -> int:
    """Inside the columns' transaction: every blind index computed again with the new key, and read back."""
    changed = 0
    for index in BLIND_INDEXES:
        for pk_value, raw, extra, stored in await _index_rows(conn, index):
            plain = plain_with_either(raw, index.context, old_key, new_key)
            if plain is None:
                if not skip_unreadable:
                    raise Refused(f"{index.context} (fila {pk_value}) no se abre con ninguna de las dos claves: no se puede rehacer "
                                  f"{index.label}.")
                continue
            value = index.compute(plain, extra, new_key)
            if value != stored:
                await conn.execute(text(f'UPDATE "{index.table}" SET "{index.column}" = :v WHERE "{index.pk}" = :k'),
                                   {"v": value, "k": pk_value})
                changed += 1
            again = (await conn.execute(text(f'SELECT "{index.column}" FROM "{index.table}" WHERE "{index.pk}" = :k'),
                                        {"k": pk_value})).scalar_one()
            if again != value:
                raise Refused(f"{index.label} (fila {pk_value}) no ha quedado como debía después de escribirlo.")
    return changed


# ───────────────────────── what is encrypted on disk ─────────────────────────
@dataclass(frozen=True)
class FileSet:
    """One kind of encrypted file on the data volume, as the rotation needs it. Each function takes the file's `item` (what its
    associated data is built from: the stored name for an upload) and an explicit key, never the configured one."""
    label: str                                              # what the report prints ("vehicle_documents/")
    files: Callable[[], Iterable[Tuple[str, str]]]          # (item, path) of every file of this kind
    folders: Callable[[], Iterable[str]]                    # where its files live (the rotation's temporaries are cleaned there)
    is_encrypted: Callable[[bytes], bool]
    decrypt: Callable[[str, bytes, bytes], bytes]           # (item, blob, key) → plain; raises when the key does not open it
    encrypt: Callable[[str, bytes, bytes], bytes]           # (item, plain, key) → blob


def _upload_set(folder: str) -> FileSet:
    def root() -> str:
        return os.path.join(get_data_dir(), folder)

    def files():
        if os.path.isdir(root()):
            for name in sorted(os.listdir(root())):
                path = os.path.join(root(), name)
                if not name.startswith(".") and os.path.isfile(path):      # ".tmp-…": unfinished writes, never uploads
                    yield name, path
    return FileSet(label=f"{folder}/", files=files, folders=lambda: [root()], is_encrypted=uploads.is_encrypted,
                   decrypt=lambda name, blob, key: uploads.decrypt_bytes(folder, name, blob, key=key),
                   encrypt=lambda name, plain, key: uploads.encrypt_bytes(folder, name, plain, key=key))


# THE list of encrypted files. The columns need no list: every EncryptedText/EncryptedJSON column of the models is found by itself
# (secrets_migration.encrypted_columns). A new kind of encrypted file is one more FileSet here (the Ebro sessions are not one: their live
# files are in memory and their lasting copy is a column, audit item 35), with its own `files` and its encrypt/decrypt taking the key
# as an argument; tests/test_key_rotation.py checks every entry.
ENCRYPTED_FILES: List[FileSet] = [_upload_set(folder) for folder in uploads.FOLDERS]


def classify_file(fileset: FileSet, item: str, blob: bytes, old_key: bytes, new_key: Optional[bytes]) -> Tuple[str, Optional[bytes]]:
    if not fileset.is_encrypted(blob):
        return "plain", None
    try:
        return "old", fileset.decrypt(item, blob, old_key)
    except Exception:  # noqa: BLE001 — any failure to open is «not this key»; each kind raises its own error
        pass
    if new_key is not None:
        try:
            fileset.decrypt(item, blob, new_key)
            return "new", None
        except Exception:  # noqa: BLE001 — as above
            pass
    return "unreadable", None


def remove_leftovers() -> int:
    """Temporary files of an earlier run that stopped before renaming them: never anything else."""
    removed = 0
    for fileset in ENCRYPTED_FILES:
        for root in fileset.folders():
            if os.path.isdir(root):
                for name in os.listdir(root):
                    if name.startswith(TEMP_PREFIX):
                        os.remove(os.path.join(root, name))
                        removed += 1
    return removed


async def _column_rows(conn):
    """(context, table, pk column, column, pk value, raw value) of every non-empty encrypted value, read raw (no decryption)."""
    out = []
    for table, pk, cols in encrypted_columns():
        for col in cols:
            rows = (await conn.execute(text(f'SELECT "{pk.name}", "{col.name}" FROM "{table.name}" WHERE "{col.name}" IS NOT NULL'))).all()
            out.extend((col.type.context, table.name, pk.name, col.name, row[0], row[1]) for row in rows)
    return out


async def survey(engine, old_key: bytes, new_key: Optional[bytes]) -> Report:
    """What every column value and every file is now. Reads only."""
    report = Report()
    for _table, _pk, cols in encrypted_columns():
        for col in cols:
            report.columns.setdefault(col.type.context, Tally())
    async with engine.connect() as conn:
        for context, _t, _p, _c, pk_value, raw in await _column_rows(conn):
            state, _ = classify_value(raw, context, old_key, new_key)
            tally = report.columns[context]
            tally.counts[state] += 1
            if state == "unreadable":
                tally.unreadable.append(str(pk_value))
    for fileset in ENCRYPTED_FILES:
        tally = report.files.setdefault(fileset.label, Tally())
        for item, path in fileset.files():
            with open(path, "rb") as fh:
                state, _ = classify_file(fileset, item, fh.read(), old_key, new_key)
            tally.counts[state] += 1
            if state == "unreadable":
                tally.unreadable.append(item)
    return report


async def other_connections(conn) -> int:
    """PostgreSQL: sessions on this database other than ours (the app still running, a psql left open). 0 elsewhere."""
    if conn.dialect.name != "postgresql":
        return 0
    return int((await conn.execute(text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()"))).scalar_one())


# ───────────────────────── rotating ─────────────────────────
def _write_synced(path: str, blob: bytes) -> None:
    with open(path, "wb") as fh:
        fh.write(blob)
        fh.flush()
        os.fsync(fh.fileno())


def prepare_files(old_key: bytes, new_key: bytes, skip_unreadable: bool) -> List[Tuple[str, str]]:
    """Step 1: (temporary, final) path of every file to rotate, each one written and read back. Raises with nothing replaced."""
    prepared: List[Tuple[str, str]] = []
    try:
        for fileset in ENCRYPTED_FILES:
            for item, path in fileset.files():
                with open(path, "rb") as fh:
                    state, plain = classify_file(fileset, item, fh.read(), old_key, new_key)
                if state == "unreadable" and not skip_unreadable:
                    raise Refused(f"El fichero {fileset.label}{item} no se abre ni con la clave actual ni con la nueva.")
                if state != "old":
                    continue
                tmp = os.path.join(os.path.dirname(path), f"{TEMP_PREFIX}{uuid.uuid4().hex}")
                prepared.append((tmp, path))
                _write_synced(tmp, fileset.encrypt(item, plain, new_key))
                with open(tmp, "rb") as fh:
                    if fileset.decrypt(item, fh.read(), new_key) != plain:
                        raise Refused(f"El fichero {fileset.label}{item} vuelto a cifrar no coincide con el original.")
    except BaseException:
        discard(prepared)
        raise
    return prepared


def discard(prepared: List[Tuple[str, str]]) -> None:
    for tmp, _path in prepared:
        try:
            os.remove(tmp)
        except OSError:
            pass


async def rotate_columns(engine, old_key: bytes, new_key: bytes, skip_unreadable: bool, ignore_connections: bool) -> int:
    """Step 2: every column value that opens with the old key, re-encrypted in one transaction and read back before the commit.
    Raises CommitUnknown when it is the COMMIT itself that fails: only then may the columns have changed."""
    rotated: List[Tuple[str, str, str, str, object, str]] = []
    written = False
    try:
        async with engine.begin() as conn:                                 # any exception in here: rolled back, nothing changed
            others = await other_connections(conn)
            if others and not ignore_connections:
                raise Refused(f"Hay {others} conexión(es) más a la base de datos: para la aplicación antes (docker compose stop app). "
                              "Si sabes qué conexión es y que no escribe, --ignore-connections.")
            for context, table, pk, col, pk_value, raw in await _column_rows(conn):
                state, plain = classify_value(raw, context, old_key, new_key)
                if state == "unreadable" and not skip_unreadable:
                    raise Refused(f"{context} (fila {pk_value}) no se abre ni con la clave actual ni con la nueva.")
                if state != "old":
                    continue
                await conn.execute(text(f'UPDATE "{table}" SET "{col}" = :v WHERE "{pk}" = :k'),
                                   {"v": crypto.encrypt(plain, context, key=new_key), "k": pk_value})
                rotated.append((context, table, pk, col, pk_value, plain))
            for context, table, pk, col, pk_value, plain in rotated:
                raw = (await conn.execute(text(f'SELECT "{col}" FROM "{table}" WHERE "{pk}" = :k'), {"k": pk_value})).scalar_one()
                if crypto.decrypt(raw, context, key=new_key) != plain:
                    raise Refused(f"{context} (fila {pk_value}) no se lee bien con la clave nueva después de escribirlo.")
            await recompute_indexes(conn, old_key, new_key, skip_unreadable)        # same transaction: never half with each key
            written = True                                                 # all that is left is the COMMIT, on leaving the block
    except Exception as ex:  # noqa: BLE001 — only to tell a failed COMMIT (outcome unknown) from a failure before it (rolled back)
        if written:
            raise CommitUnknown(f"{type(ex).__name__}: {ex}") from ex
        raise
    return len(rotated)


def replace_files(prepared: List[Tuple[str, str]]) -> int:
    """Step 3. Returns how many were renamed; raises OSError, after removing the temporary files left, if one fails."""
    done = 0
    try:
        for tmp, path in prepared:
            os.replace(tmp, path)
            done += 1
    except OSError:
        discard(prepared[done:])
        raise
    return done


# ───────────────────────── what the operator reads ─────────────────────────
STATE_LABELS = (("old", "con la clave actual"), ("new", "ya con la nueva"), ("plain", "en claro"), ("unreadable", "ilegibles"))


def print_report(report: Report, with_new: bool) -> None:
    labels = [(s, label) for s, label in STATE_LABELS if with_new or s != "new"]
    print("Columnas cifradas:")
    for context, tally in report.columns.items():
        print(f"  {context}: " + ", ".join(f"{tally.counts[s]} {label}" for s, label in labels)
              + (f"  ← filas {', '.join(tally.unreadable[:10])}" if tally.unreadable else ""))
    print("Ficheros cifrados (volumen de datos):")
    for label, tally in report.files.items():
        print(f"  {label}: " + ", ".join(f"{tally.counts[s]} {label}" for s, label in labels)
              + (f"  ← {', '.join(tally.unreadable[:10])}" if tally.unreadable else ""))
    if report.indexes:
        print("Índices para buscar sin descifrar:")
        for label, tally in report.indexes.items():
            print(f"  {label}: {tally.counts['ok']} al día con la clave en uso, {tally.counts['stale']} desfasados"
                  + (f"  ← filas {', '.join(tally.unreadable[:10])}" if tally.unreadable else ""))


async def run(args, engine) -> int:
    if args.retire_key_file:
        try:
            print(retire_key_file())
            return OK
        except Refused as ex:
            print(f"NO SE HA RETIRADO: {ex}", file=sys.stderr)
            return REFUSED
    try:
        old_key, source = configured_key()
        print(f"Clave en uso: {source}.")
        if args.verify:
            report = await survey(engine, old_key, None)
            async with engine.connect() as conn:
                await survey_indexes(conn, old_key, report)
            print_report(report, with_new=False)
            bad = report.total("unreadable")
            stale = sum(t.counts["stale"] for t in report.indexes.values())
            print(f"Comprobación: {'todo se descifra con la clave en uso' if not bad else f'{bad} valor(es) o fichero(s) NO se descifran'}.")
            if stale:
                print(f"Además, {stale} índice(s) no corresponden a la clave en uso: esas cuentas de Ebro no se encuentran por su teléfono.")
            return OK if not (bad or stale) else HALF_WAY
        new_key = new_key_from_env(old_key, required=args.apply or args.untouched)
        report = await survey(engine, old_key, new_key)
        if args.untouched:
            with_new = report.total("new")
            print(f"{with_new} valor(es) o fichero(s) están ya cifrados con la clave nueva." if with_new
                  else "Nada está cifrado todavía con la clave nueva.")
            return TOUCHED if with_new else OK
        print_report(report, with_new=new_key is not None)
        unreadable = report.total("unreadable")
        if not args.apply:
            print("Simulación: no se ha cambiado nada." + ("" if new_key else f" (Sin {NEW_KEY_ENV}: solo se ha mirado la clave actual.)"))
            if unreadable:
                print(f"AVISO: {unreadable} valor(es) o fichero(s) no se abren. ¿Es la clave de este servidor? Sin resolverlo, --apply se negará "
                      "(o, si sabes que son datos rotos, --skip-unreadable los deja como están).")
                return REFUSED
            return OK
        if not args.backup_checked:
            raise Refused("Antes de --apply hace falta una copia comprobada de la base de datos, del volumen de datos y del .env "
                          "(deploy/rotate-key.sh la hace); después añade --backup-checked.")
        if unreadable and not args.skip_unreadable:
            raise Refused(f"{unreadable} valor(es) o fichero(s) no se abren con ninguna de las dos claves: no se cambia nada.")
        leftovers = remove_leftovers()
        if leftovers:
            print(f"Borrados {leftovers} temporales de una pasada anterior que no terminó.")
        prepared = prepare_files(old_key, new_key, args.skip_unreadable)                 # 1
        try:
            columns = await rotate_columns(engine, old_key, new_key, args.skip_unreadable, args.ignore_connections)   # 2
        except BaseException:
            discard(prepared)
            raise
    except Refused as ex:
        print(f"NO SE HA CAMBIADO NADA: {ex}", file=sys.stderr)
        return REFUSED
    except CommitUnknown as ex:
        print(f"PARADO A MEDIAS: la base de datos no ha confirmado el cambio de las columnas ({ex}), así que pueden haber quedado con "
              "la clave nueva o seguir con la de antes. No arranques la aplicación ni cambies el .env: comprueba que la base de datos "
              "responde y vuelve a ejecutar lo mismo con las mismas dos claves; terminará lo que falte.", file=sys.stderr)
        return HALF_WAY
    except Exception as ex:  # noqa: BLE001 — before step 3 a failure leaves everything as it was: the transaction rolls back, the temporaries go
        print(f"NO SE HA CAMBIADO NADA: error inesperado ({type(ex).__name__}: {ex}). Arregla la causa y vuelve a probar.", file=sys.stderr)
        return REFUSED
    try:
        files = replace_files(prepared)                                                  # 3
    except OSError as ex:
        print(f"PARADO A MEDIAS: las columnas ya están con la clave nueva, pero un fichero no se pudo reemplazar ({ex}). No arranques la "
              f"aplicación ni cambies el .env: arregla la causa (¿disco lleno, permisos?) y vuelve a ejecutar lo mismo con las mismas dos "
              "claves; terminará lo que falta.", file=sys.stderr)
        return HALF_WAY
    print(f"Hecho: {columns} valor(es) y {files} fichero(s) cifrados con la clave nueva. Ahora pon la clave nueva en ENCRYPTION_KEY del .env "
          "y arranca la aplicación; después, --verify.")
    return OK


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.db.key_rotation", description=(
        f"Cambia la clave de cifrado del servidor. La clave nueva va en la variable de entorno {NEW_KEY_ENV}. Sin --apply solo "
        "simula. Con la aplicación parada. Guía: docs/instalacion.md, «Cambiar la clave de cifrado»."))
    parser.add_argument("--apply", action="store_true", help="cifrar de verdad con la clave nueva (sin esto, solo simula)")
    parser.add_argument("--backup-checked", action="store_true", help="confirma que hay una copia comprobada de la base, el volumen y el .env")
    parser.add_argument("--verify", action="store_true", help="comprobar que todo se descifra con la clave configurada ahora")
    parser.add_argument("--retire-key-file", action="store_true",
                        help=f"tras rotar: renombrar {crypto.KEY_FILENAME} si lleva otra clave que ENCRYPTION_KEY (la vieja)")
    parser.add_argument("--skip-unreadable", action="store_true", help="dejar como están los valores que no abre ninguna de las dos claves")
    parser.add_argument("--ignore-connections", action="store_true", help="seguir aunque haya otras conexiones a la base de datos")
    parser.add_argument("--untouched", action="store_true",
                        help="solo mirar si hay algo cifrado ya con la clave nueva: sale con 0 si no hay nada y con 3 si lo hay")
    args = parser.parse_args(argv)
    from app.db.session import engine

    async def go() -> int:
        try:
            return await run(args, engine)
        finally:
            await engine.dispose()
    return asyncio.run(go())


if __name__ == "__main__":
    sys.exit(main())
