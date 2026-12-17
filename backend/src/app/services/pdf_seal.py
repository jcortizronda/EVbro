"""The server's seal on a PDF: a digital signature (PAdES, `adbe.pkcs7.detached`) that makes any later change to the file show.

What it proves: that the PDF is the one this EVbro server made, byte for byte, when it was sealed. A PDF reader (Adobe Acrobat,
the phone's viewer…) shows the signature and says «the document has been modified» if anybody touches it afterwards. What it does
not prove: who the server is. The certificate is the server's own (self-signed), so readers show the signer as «unknown» unless
whoever checks it trusts that certificate; a certificate recognised by Adobe (AATL) costs money every year.

How: the PDF that reportlab writes gets an **incremental update** (the original bytes stay as they are) with an invisible signature
field on the first page, and the CMS signature (made with `cryptography`, which the app already uses for Web Push) goes into the
`/Contents` gap that the `/ByteRange` leaves out.

The key: `DATA_DIR/pdf_seal_key.pem` (0600, generated the first time, like the VAPID key) and its certificate next to it. If it is
lost, a new one is made: PDFs sealed before keep their own certificate inside and can still be checked.
"""
from __future__ import annotations

import datetime
import logging
import os
import re
import threading
from typing import Optional, Tuple

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID

from app.config import get_data_dir

_LOGGER = logging.getLogger("app.services.pdf_seal")

KEY_FILENAME = "pdf_seal_key.pem"
CERT_FILENAME = "pdf_seal_cert.pem"
CONTENTS_BYTES = 8192                       # room for the CMS signature (an RSA-2048 one with its certificate is about 1.5 KB)
_lock = threading.Lock()


# ───────────────────────── the server's key and certificate ─────────────────────────
def _paths() -> Tuple[str, str]:
    base = get_data_dir()
    return os.path.join(base, KEY_FILENAME), os.path.join(base, CERT_FILENAME)


def _new_identity() -> Tuple[rsa.RSAPrivateKey, x509.Certificate]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "EVbro"), x509.NameAttribute(NameOID.ORGANIZATION_NAME, "EVbro")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=True, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
                                         encipher_only=False, decipher_only=False), critical=True)
            .sign(key, hashes.SHA256()))
    return key, cert


def identity() -> Tuple[rsa.RSAPrivateKey, x509.Certificate]:
    """The server's seal key and certificate, made and kept the first time they are needed."""
    key_path, cert_path = _paths()
    with _lock:
        try:
            with open(key_path, "rb") as f:
                key = serialization.load_pem_private_key(f.read(), password=None)
            with open(cert_path, "rb") as f:
                cert = x509.load_pem_x509_certificate(f.read())
            if cert.public_key().public_numbers() == key.public_key().public_numbers():
                return key, cert
            _LOGGER.warning("The PDF seal certificate does not match its key: making a new pair")
        except (OSError, ValueError):
            pass
        key, cert = _new_identity()
        os.makedirs(os.path.dirname(key_path), exist_ok=True)
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        with open(cert_path, "wb") as f:
            f.write(cert.public_bytes(serialization.Encoding.PEM))
        _LOGGER.info("Made the PDF seal key (%s)", KEY_FILENAME)
        return key, cert


# ───────────────────────── the incremental update ─────────────────────────
def _pdf_text(value: str) -> str:
    """A PDF literal string (Latin-1, with its specials escaped)."""
    safe = value.encode("latin-1", "replace").decode("latin-1")
    return "(" + safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"


def _object(pdf: bytes, number: int) -> bytes:
    """The dictionary of object `number` as it was last written (`N 0 obj << … >> endobj`)."""
    matches = list(re.finditer(rb"(?<![0-9])%d 0 obj\s*(.*?)\s*endobj" % number, pdf, re.S))
    if not matches:
        raise ValueError(f"object {number} not found")
    body = matches[-1].group(1).strip()
    if not (body.startswith(b"<<") and body.endswith(b">>")):
        raise ValueError(f"object {number} is not a dictionary")
    return body


def _add_to_dict(body: bytes, entry: bytes) -> bytes:
    return body[:-2].rstrip() + b"\n" + entry + b"\n>>"


def _trailer(pdf: bytes) -> Tuple[int, int, int]:
    """(root object, size, offset of the last xref) of a PDF with a classic xref table, like reportlab's."""
    start = re.findall(rb"startxref\s+(\d+)\s+%%EOF", pdf)
    trailer = pdf[pdf.rfind(b"trailer"):]
    root = re.search(rb"/Root\s+(\d+)\s+0\s+R", trailer)
    size = re.search(rb"/Size\s+(\d+)", trailer)
    if not (start and root and size):
        raise ValueError("not a PDF with a classic xref table")
    return int(root.group(1)), int(size.group(1)), int(start[-1])


def _first_page(pdf: bytes, root: int) -> int:
    pages = re.search(rb"/Pages\s+(\d+)\s+0\s+R", _object(pdf, root))
    kids = re.search(rb"/Kids\s*\[\s*(\d+)\s+0\s+R", _object(pdf, int(pages.group(1)))) if pages else None
    if not kids:
        raise ValueError("first page not found")
    return int(kids.group(1))


def seal(pdf: bytes, reason: str, location: str = "", when: Optional[datetime.datetime] = None) -> bytes:
    """`pdf` with the server's signature added. Raises ValueError for a PDF it cannot update (never one made by reportlab)."""
    key, cert = identity()
    root, size, prev = _trailer(pdf)
    page = _first_page(pdf, root)
    catalog, page_dict = _object(pdf, root), _object(pdf, page)
    if b"/AcroForm" in catalog:
        raise ValueError("the PDF already has a form")
    sig_n, field_n = size, size + 1
    when = when or datetime.datetime.now(datetime.timezone.utc)
    stamp = when.strftime("D:%Y%m%d%H%M%S+00'00'")

    if b"/Annots" in page_dict:
        page_dict = re.sub(rb"/Annots\s*\[", b"/Annots [%d 0 R " % field_n, page_dict, count=1)
    else:
        page_dict = _add_to_dict(page_dict, b"/Annots [%d 0 R]" % field_n)
    catalog = _add_to_dict(catalog, b"/AcroForm << /Fields [%d 0 R] /SigFlags 3 >>" % field_n)

    placeholder_range = b"/ByteRange [0 0000000000 0000000000 0000000000]"
    sig = (b"<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached " + placeholder_range
           + b" /Contents <" + b"0" * (CONTENTS_BYTES * 2) + b"> /M " + _pdf_text(stamp).encode("latin-1")
           + b" /Name (EVbro) /Reason " + _pdf_text(reason).encode("latin-1")
           + (b" /Location " + _pdf_text(location).encode("latin-1") if location else b"") + b" >>")
    field = (b"<< /Type /Annot /Subtype /Widget /FT /Sig /T (EVbro) /V %d 0 R /F 132 /Rect [0 0 0 0] /P %d 0 R >>"
             % (sig_n, page))

    out = bytearray(pdf if pdf.endswith(b"\n") else pdf + b"\n")
    offsets = {}
    for number, body in ((root, catalog), (page, page_dict), (sig_n, sig), (field_n, field)):
        offsets[number] = len(out)
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n"
    for number in sorted(offsets):
        out += b"%d 1\n%010d 00000 n \n" % (number, offsets[number])
    out += (b"trailer\n<< /Size %d /Root %d 0 R /Prev %d >>\nstartxref\n%d\n%%%%EOF\n" % (size + 2, root, prev, xref))

    # the gap of the signature, and what is signed: everything but the gap
    gap_start = out.index(b"/Contents <", offsets[sig_n]) + len(b"/Contents ")
    gap_end = gap_start + CONTENTS_BYTES * 2 + 2
    byte_range = b"/ByteRange [0 %010d %010d %010d]" % (gap_start, gap_end, len(out) - gap_end)
    at = out.index(placeholder_range, offsets[sig_n])
    out[at:at + len(placeholder_range)] = byte_range
    signed = bytes(out[:gap_start]) + bytes(out[gap_end:])
    cms = (pkcs7.PKCS7SignatureBuilder().set_data(signed).add_signer(cert, key, hashes.SHA256())
           .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary]))   # Binary: the bytes as they are (no MIME line endings)
    hexed = cms.hex().encode("ascii")
    if len(hexed) > CONTENTS_BYTES * 2:
        raise ValueError("the signature does not fit")
    out[gap_start + 1:gap_start + 1 + len(hexed)] = hexed
    return bytes(out)
