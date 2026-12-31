"""Private Filing Cabinet: a local document library and form-filling profile.

State lives in two places next to this file: cabinet.db (SQLite) and storage/.
The server listens on 127.0.0.1 only and makes no outside network calls.
"""
import ctypes
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.request
import uuid
import webbrowser
import zipfile
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

import pypdfium2 as pdfium
import pytesseract
from flask import Flask, Response, jsonify, request, send_file
from PIL import Image, ImageOps
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

# --- Configuration -----------------------------------------------------------

# The built exe keeps its data next to itself; index.html is packed inside it.
FROZEN = getattr(sys, "frozen", False)
APP_DIR = Path(sys.executable if FROZEN else __file__).resolve().parent
RESOURCES = Path(getattr(sys, "_MEIPASS", APP_DIR))
HOME = Path(os.environ.get("CABINET_HOME", APP_DIR)).resolve()  # override used by the tests
DB_PATH = HOME / "cabinet.db"
STORAGE = HOME / "storage"
TMP = STORAGE / "_tmp"
TESSDATA = APP_DIR / "tessdata"

HOST, PORT = "127.0.0.1", 5000
BASE_URL = f"http://{HOST}:{PORT}"
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
# Fixed by the "key" in extension/manifest.json. No other extension may write here.
EXTENSION_ORIGIN = "chrome-extension://cfndkkolpdpklllnhkopabdjnkmagcgo"

SCHEMA_VERSION = 6
MAX_UPLOAD = 64 * 1024 * 1024
UPLOAD_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png"}
RENDER_DPI = 200
MAX_RENDER_SIDE = 5000
JPEG_QUALITY = 95
EXPIRY_WARNING_DAYS = 90

log = logging.getLogger("cabinet")

# --- Seed vocabulary ---------------------------------------------------------

CATEGORIES = ["personal", "academic", "professional", "financial", "legal", "medical", "application", "other"]
PERSONS = ["self", "father", "mother", "guardian", "spouse", "sibling", "child", "employee", "other"]
ATTESTATIONS = ["original", "true_copy", "notarized", "attested", "apostilled", "embassy_attested",
                "ministry_attested", "certified"]
TARGET_KINDS = ["application", "organization", "program", "project", "person", "other"]
OCR_LANGUAGES = ["eng", "ben", "ben+eng", "hin", "ara", "fra", "spa", "deu", "rus", "chi_sim", "jpn"]
# What a document is best used for. Suggestions only: any other word can be typed.
USES = ["professional", "europass", "scholarship", "university", "visa"]
FIELD_TYPES = ["string", "number", "date", "enum", "bool"]

SEED_TYPES = {
    "personal": "photo passport national_id birth_certificate driving_license signature biometric_data",
    "academic": "high_school_certificate high_school_transcript bachelor_certificate bachelor_transcript "
                "master_certificate master_transcript phd_certificate language_test_score entrance_exam_score "
                "student_id",
    "professional": "resume_cv cover_letter reference_letter* employment_letter experience_certificate "
                    "salary_slip* professional_license portfolio",
    "financial": "bank_statement* income_certificate tax_return* sponsor_letter* financial_affidavit* "
                 "invoice* receipt* loan_document",
    "legal": "affidavit power_of_attorney contract police_clearance no_objection_certificate court_order deed",
    "medical": "medical_report* prescription* vaccination_record insurance_policy disability_certificate",
    "application": "application_form* statement_of_purpose* motivation_letter* research_proposal* study_plan* "
                   "recommendation_letter* personal_statement*",
    "other": "other*",
}  # a trailing * marks a type that needs a variant
LABELS = {"resume_cv": "Resume / CV", "national_id": "National ID", "student_id": "Student ID",
          "phd_certificate": "PhD Certificate", "statement_of_purpose": "Statement of Purpose",
          "power_of_attorney": "Power of Attorney", "no_objection_certificate": "No Objection Certificate"}

# --- Profile fields used for form filling ------------------------------------
# (key, label, group, private, other names a form may use for it)

FACT_PRESETS = [
    ("full_name", "Full name", "Identity", 0, ["name", "applicant name", "complete name", "first and last name"]),
    ("given_name", "Given name", "Identity", 0, ["first name", "forename", "given names"]),
    ("middle_name", "Middle name", "Identity", 0, []),
    ("surname", "Surname", "Identity", 0, ["last name", "family name"]),
    ("date_of_birth", "Date of birth", "Identity", 0, ["birth date", "dob", "birthday"]),
    ("place_of_birth", "Place of birth", "Identity", 0, ["birth place", "birthplace", "city of birth"]),
    ("gender", "Gender", "Identity", 0, ["sex"]),
    ("marital_status", "Marital status", "Identity", 0, ["civil status"]),
    ("nationality", "Nationality", "Identity", 0, ["citizenship", "country of citizenship"]),
    ("religion", "Religion", "Identity", 0, []),
    ("blood_group", "Blood group", "Identity", 0, ["blood type"]),
    ("father_name", "Father's name", "Family", 0, ["father full name"]),
    ("mother_name", "Mother's name", "Family", 0, ["mother full name"]),
    ("spouse_name", "Spouse's name", "Family", 0, ["spouse full name", "husband name", "wife name"]),
    ("email", "Email", "Contact", 0, ["email address", "e mail", "email id"]),
    ("phone", "Phone", "Contact", 0, ["phone number", "contact number", "whatsapp number"]),
    ("address_line1", "Address line 1", "Address", 0, ["street", "street address", "address 1"]),
    ("address_line2", "Address line 2", "Address", 0, ["address 2", "apartment"]),
    ("city", "City", "Address", 0, ["town"]),
    ("state", "State / Division", "Address", 0, ["state", "province", "division", "region"]),
    ("postal_code", "Postal code", "Address", 0, ["zip", "zip code", "postcode", "post code"]),
    ("country", "Country", "Address", 0, ["country of residence"]),
    ("permanent_address", "Permanent address", "Address", 0, []),
    ("passport_number", "Passport number", "ID numbers", 1, []),
    ("passport_issue_date", "Passport issue date", "ID numbers", 0, ["passport date of issue"]),
    ("passport_expiry_date", "Passport expiry date", "ID numbers", 0, ["passport date of expiry"]),
    ("national_id_number", "National ID number", "ID numbers", 1, ["national id", "nid", "national identity number", "id card number"]),
    ("birth_certificate_number", "Birth certificate number", "ID numbers", 1, ["birth registration number"]),
    ("tax_id_number", "Tax ID number", "ID numbers", 1, ["tin", "taxpayer identification number"]),
    ("bank_account_number", "Bank account number", "ID numbers", 1, ["account number"]),
    ("highest_degree", "Highest degree", "Education and work", 0, ["degree", "highest qualification"]),
    ("institution", "Institution", "Education and work", 0, ["university", "college", "institution name", "school name"]),
    ("major", "Major / Subject", "Education and work", 0, ["major", "field of study", "subject"]),
    ("graduation_year", "Graduation year", "Education and work", 0, ["passing year", "year of graduation"]),
    ("gpa", "GPA", "Education and work", 0, ["cgpa", "grade point average"]),
    ("occupation", "Occupation", "Education and work", 0, ["profession"]),
    ("job_title", "Job title", "Education and work", 0, ["designation", "position"]),
    ("employer", "Employer", "Education and work", 0, ["company", "company name", "employer name", "organization"]),
    ("linkedin", "LinkedIn", "Education and work", 0, ["linkedin url", "linkedin profile"]),
    ("website", "Website", "Education and work", 0, ["portfolio url", "personal website"]),
]
PRESET_BY_KEY = {p[0]: p for p in FACT_PRESETS}
ID_DOCUMENTS = {"passport", "national_id", "birth_certificate"}
GENERIC_NUMBER_KEYS = {"number", "no", "id", "nid", "passport", "registration_number"}

# --- Errors and small helpers ------------------------------------------------


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_id():
    return uuid.uuid4().hex[:12]


def slug(text):
    """Letters, digits and combining marks of any script; everything else becomes one hyphen."""
    out = []
    for ch in unicodedata.normalize("NFKC", text):
        kind = unicodedata.category(ch)
        if kind[0] in "LMN":
            out.append(ch)
        elif kind != "Cf":  # zero-width joiners vanish instead of splitting a word
            out.append("-")
    return re.sub(r"-+", "-", "".join(out)).strip("-").upper()


def fact_key(text):
    return slug(text).lower().replace("-", "_")


def humanize(key):
    words = key.replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def text_value(value, name, limit=300):
    if value is None:
        return ""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise ApiError(f"{name} must be text")
    value = str(value).strip()
    if len(value) > limit:
        raise ApiError(f"{name} is too long (limit {limit} characters)")
    return value


def date_value(value, name):
    value = text_value(value, name)
    if not value:
        return ""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ApiError(f"{name} must be a date like 2025-01-31") from None


def pairs_value(value, name):
    if not isinstance(value or {}, dict):
        raise ApiError(f"{name} must be a set of key = value pairs")
    pairs = {text_value(k, name, 80): text_value(v, name) for k, v in (value or {}).items()}
    return {k: v for k, v in pairs.items() if k and v}


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError("Expected a JSON object")
    return data


def ok(**values):
    return jsonify(ok=True, **values)


# --- Database ----------------------------------------------------------------

LOCK = threading.RLock()  # held by every write, so files and database change together

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS doc_types (
  key TEXT PRIMARY KEY, label TEXT NOT NULL, category TEXT NOT NULL,
  multi_variant INTEGER NOT NULL DEFAULT 0, builtin INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS custom_fields (
  name TEXT PRIMARY KEY, type TEXT NOT NULL, options TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS documents (
  id TEXT PRIMARY KEY, doc_type TEXT NOT NULL, person TEXT NOT NULL,
  variant TEXT NOT NULL, variant_key TEXT NOT NULL, attestation TEXT NOT NULL,
  target TEXT NOT NULL, issuing_authority TEXT NOT NULL, issuing_country TEXT NOT NULL,
  issue_date TEXT NOT NULL, expiry_date TEXT NOT NULL,
  reference_numbers TEXT NOT NULL, scores TEXT NOT NULL, tags TEXT NOT NULL,
  custom TEXT NOT NULL, notes TEXT NOT NULL,
  files TEXT NOT NULL, source_format TEXT NOT NULL, rotations TEXT NOT NULL, ocr TEXT NOT NULL,
  uploaded_at TEXT NOT NULL, verified_at TEXT NOT NULL,
  UNIQUE (doc_type, person, variant_key));
CREATE TABLE IF NOT EXISTS facts (
  person TEXT NOT NULL, key TEXT NOT NULL, label TEXT NOT NULL, value TEXT NOT NULL,
  private INTEGER NOT NULL DEFAULT 0, position INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (person, key));
CREATE TABLE IF NOT EXISTS sections (
  person TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
  private INTEGER NOT NULL DEFAULT 0, position INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (person, title));
CREATE TABLE IF NOT EXISTS asked_fields (
  person TEXT NOT NULL, key TEXT NOT NULL, label TEXT NOT NULL, options TEXT NOT NULL DEFAULT '[]',
  site TEXT NOT NULL DEFAULT '', signatures TEXT NOT NULL DEFAULT '[]', dismissed INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (person, key));
"""
JSON_COLUMNS = {"target", "reference_numbers", "scores", "tags", "custom", "files", "rotations", "ocr"}
META_LISTS = {"categories": CATEGORIES, "persons": PERSONS, "attestations": ATTESTATIONS,
              "target_kinds": TARGET_KINDS, "ocr_languages": OCR_LANGUAGES}


@contextmanager
def db(write=False):
    con = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA secure_delete = ON")  # deleted personal data is overwritten, not just unlinked
    if write:
        LOCK.acquire()
    try:
        if write:
            con.execute("BEGIN IMMEDIATE")
        yield con
        if write:
            con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()
        if write:
            LOCK.release()


def init_storage():
    TMP.mkdir(parents=True, exist_ok=True)
    with db() as con:
        con.executescript(SCHEMA)
    with db(write=True) as con:
        if "use_for" not in {r["name"] for r in con.execute("PRAGMA table_info(documents)")}:  # added in version 4
            con.execute("ALTER TABLE documents ADD COLUMN use_for TEXT NOT NULL DEFAULT ''")
        con.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (json.dumps(SCHEMA_VERSION),))
        if con.execute("SELECT 1 FROM meta LIMIT 1").fetchone():
            return
        values = {"schema_version": SCHEMA_VERSION, "created": now(), **META_LISTS}
        con.executemany("INSERT INTO meta VALUES (?, ?)", [(k, json.dumps(v)) for k, v in values.items()])
        for category, names in SEED_TYPES.items():
            for name in names.split():
                key = name.rstrip("*")
                con.execute("INSERT INTO doc_types VALUES (?, ?, ?, ?, 1)",
                            (key, LABELS.get(key, key.replace("_", " ").title()), category, name.endswith("*")))
        con.execute("INSERT INTO custom_fields VALUES ('priority', 'enum', ?)",
                    (json.dumps(["high", "medium", "low"]),))


def load_meta(con):
    meta = {r["key"]: json.loads(r["value"]) for r in con.execute("SELECT * FROM meta")}
    meta["doc_types"] = [
        {**dict(r), "multi_variant": bool(r["multi_variant"]), "builtin": bool(r["builtin"])}
        for r in con.execute("SELECT * FROM doc_types ORDER BY label COLLATE NOCASE")]
    meta["custom_fields_defined"] = [
        {"name": r["name"], "type": r["type"], "options": json.loads(r["options"])}
        for r in con.execute("SELECT * FROM custom_fields ORDER BY rowid")]
    typed = [r[0] for r in con.execute("SELECT DISTINCT use_for FROM documents WHERE use_for != '' ORDER BY use_for")]
    meta["uses"] = list(dict.fromkeys(USES + typed))
    return meta


def row_to_doc(row):
    doc = {k: json.loads(row[k]) if k in JSON_COLUMNS else row[k] for k in row.keys()}
    del doc["variant_key"]
    return doc


def get_doc(con, doc_id):
    row = con.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if not row:
        raise ApiError("Record not found", 404)
    return row_to_doc(row)


def all_docs(con):
    return [row_to_doc(r) for r in con.execute("SELECT * FROM documents ORDER BY verified_at DESC, rowid DESC")]


def save_doc(con, doc, insert=False):
    values = {**doc, "variant_key": slug(doc["variant"])}
    values = {k: json.dumps(v, ensure_ascii=False) if k in JSON_COLUMNS else v for k, v in values.items()}
    if insert:
        marks = ", ".join(f":{k}" for k in values)
        con.execute(f"INSERT INTO documents ({', '.join(values)}) VALUES ({marks})", values)
    else:
        sets = ", ".join(f"{k} = :{k}" for k in values if k != "id")
        con.execute(f"UPDATE documents SET {sets} WHERE id = :id", values)


# --- File changes that can be rolled back ------------------------------------


def move_file(src, dst):
    """os.replace, with a short retry because Windows virus scanners briefly lock new files."""
    for attempt in range(6):
        try:
            return os.replace(src, dst)
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.15)


class FileSwap:
    """Moves and removes files as one unit. Any error inside the `with` block undoes all of them."""

    def __enter__(self):
        LOCK.acquire()
        self.backup = TMP / f"swap_{new_id()}"
        self.backup.mkdir()
        self.undo = []
        return self

    def remove(self, path):
        if path.exists():
            kept = self.backup / f"{len(self.undo)}_{path.name[-40:]}"
            move_file(path, kept)
            self.undo.append((kept, path))

    def move(self, src, dst):
        self.remove(dst)
        move_file(src, dst)
        self.undo.append((dst, src))

    def __exit__(self, error_type, error, trace):
        try:
            if error_type:
                for current, original in reversed(self.undo):
                    original.parent.mkdir(parents=True, exist_ok=True)
                    move_file(current, original)
            shutil.rmtree(self.backup, ignore_errors=True)
        finally:
            LOCK.release()


# --- Naming ------------------------------------------------------------------


def make_stem(doc, own_stem=None):
    """{DOC_TYPE}[_{VARIANT}]_{PERSON}_{ATTESTATION}_{DATE}[_exp-{DATE}][_v{N}]"""
    parts = [doc["doc_type"].upper()]
    if doc["variant"]:
        parts.append(slug(doc["variant"])[:60])
    parts += [slug(doc["person"])[:40], doc["attestation"].upper(), doc["issue_date"] or "UNDATED"]
    if doc["expiry_date"]:
        parts.append(f"exp-{doc['expiry_date']}")
    base = stem = "_".join(parts)
    n = 1
    while stem != own_stem and any((STORAGE / f"{stem}{ext}").exists() for ext in (".pdf", ".jpg", ".png")):
        n += 1
        stem = f"{base}_v{n}"
    return stem


def file_names(stem, image_ext, n_pages):
    """The PDF name, then one image name per page. Page 1 shares the PDF's exact stem."""
    pages = [f"{stem}.{image_ext}"] + [f"{stem}_p{n}.{image_ext}" for n in range(2, n_pages + 1)]
    return f"{stem}.pdf", pages


def files_block(stem, image_ext, n_pages):
    pdf, pages = file_names(stem, image_ext, n_pages)

    def entry(name):
        return {"filename": name, "bytes": (STORAGE / name).stat().st_size}

    return {"stem": stem, "pdf": entry(pdf), "images": [entry(p) for p in pages],
            "image_format": image_ext, "n_pages": n_pages}


def doc_paths(doc):
    files = doc["files"]
    return [STORAGE / files["pdf"]["filename"]] + [STORAGE / i["filename"] for i in files["images"]]


# --- Normalizing: every upload becomes one PDF plus one image per page -------

PDF_LOCK = threading.RLock()  # PDFium is not thread-safe


def render_page(pdf, index, out):
    page = pdf[index]
    scale = min(RENDER_DPI / 72, MAX_RENDER_SIDE / max(page.get_size()))
    page.render(scale=scale).to_pil().convert("RGB").save(out, quality=JPEG_QUALITY, dpi=(RENDER_DPI, RENDER_DPI))


def open_pdf(path):
    pdf = pdfium.PdfDocument(path.read_bytes())  # from memory, so Windows keeps no lock on the file
    pdf.init_forms()  # draws the filled-in values of form fields
    return pdf


def normalize(original, work):
    """Build work/doc.pdf and work/pages/N.ext from an uploaded file. The content decides the type."""
    pages = work / "pages"
    shutil.rmtree(pages, ignore_errors=True)
    pages.mkdir(parents=True)
    with original.open("rb") as handle:
        is_pdf = b"%PDF-" in handle.read(1024)

    if is_pdf:
        with PDF_LOCK:
            try:
                pdf = open_pdf(original)
            except pdfium.PdfiumError as exc:
                reason = "is password-protected. Remove the password first" if "password" in str(exc).lower() \
                    else "is damaged or unreadable"
                raise ApiError(f"This PDF {reason}") from exc
            try:
                count = len(pdf)
                if not count:
                    raise ApiError("This PDF has no pages")
                for n in range(count):
                    render_page(pdf, n, pages / f"{n}.jpg")
            finally:
                pdf.close()
        shutil.copyfile(original, work / "doc.pdf")
        return {"source_format": "pdf", "image_ext": "jpg", "n_pages": count}

    try:
        with Image.open(original) as img:
            if img.format not in ("JPEG", "MPO", "PNG"):
                raise ApiError("Unsupported file type. Use PDF, JPG or PNG")
            ext = "png" if img.format == "PNG" else "jpg"
            turned = img.getexif().get(0x0112, 1) != 1  # phone photos store rotation as a flag
            img.load()
            image = ImageOps.exif_transpose(img)
            target = pages / f"0.{ext}"
            if turned or img.format == "MPO" or (ext == "jpg" and img.mode not in ("RGB", "L")):
                save_image(image, target)
            else:
                shutil.copyfile(original, target)
            flat = image.convert("RGBA")
            page = Image.new("RGB", flat.size, "white")
            page.paste(flat, mask=flat.getchannel("A"))
    except ApiError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ApiError("This image is damaged, too large or not a real JPG/PNG") from exc
    # Scale so the longer side is about an A4 page.
    page.save(work / "doc.pdf", resolution=max(72, max(page.size) / 11.69), quality=JPEG_QUALITY)
    return {"source_format": ext, "image_ext": ext, "n_pages": 1}


def save_image(image, path):
    if path.suffix == ".png":
        image.save(path)
    else:
        image.convert("L" if image.mode == "L" else "RGB").save(path, quality=JPEG_QUALITY)


def rotate_files(pdf_path, image_path, page, degrees, from_pdf, work):
    """Write rotated copies into work/. The PDF page only gets a rotation flag, so it loses no quality."""
    new_pdf, new_image = work / "rotated.pdf", work / f"rotated{image_path.suffix}"
    with PDF_LOCK:
        pdf = open_pdf(pdf_path)
        try:
            pdf[page].set_rotation((pdf[page].get_rotation() + degrees) % 360)
            pdf.save(str(new_pdf))
        finally:
            pdf.close()
        if from_pdf:
            pdf = open_pdf(new_pdf)
            try:
                render_page(pdf, page, new_image)
            finally:
                pdf.close()
    if not from_pdf:
        turn = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}
        with Image.open(image_path) as img:
            save_image(img.transpose(turn[degrees]), new_image)
    return new_pdf, new_image


def rotation_args(data, n_pages):
    try:
        degrees, page = int(data.get("degrees", 0)) % 360, int(data.get("page", 0))
    except (TypeError, ValueError):
        raise ApiError("degrees and page must be numbers") from None
    if degrees not in (90, 180, 270):
        raise ApiError("degrees must be 90, -90 or 180")
    if not 0 <= page < n_pages:
        raise ApiError("No such page")
    return degrees, page


# --- OCR ---------------------------------------------------------------------

OCR_LOCK = threading.Lock()


def find_tesseract():
    if shutil.which("tesseract"):
        return
    for root in (os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA", "") + "/Programs"):
        exe = Path(root or "") / "Tesseract-OCR" / "tesseract.exe"
        if exe.exists():
            pytesseract.pytesseract.tesseract_cmd = str(exe)
            return


def run_ocr(images, lang, engine="tesseract"):
    if engine != "tesseract":
        raise ApiError("Unknown OCR engine")
    with db() as con:
        if lang not in load_meta(con)["ocr_languages"]:
            raise ApiError("Unknown OCR language")
    texts, weighted, total = [], 0.0, 0
    with OCR_LOCK:
        local = all((TESSDATA / f"{part}.traineddata").exists() for part in lang.split("+"))
        previous = os.environ.pop("TESSDATA_PREFIX", None)
        if local:
            os.environ["TESSDATA_PREFIX"] = str(TESSDATA)
        elif previous:
            os.environ["TESSDATA_PREFIX"] = previous
        try:
            for path in images:
                with Image.open(path) as img:
                    data = pytesseract.image_to_data(img.convert("RGB"), lang=lang,
                                                     output_type=pytesseract.Output.DICT)
                lines, last = [], None
                for i, word in enumerate(data["text"]):
                    if not word.strip():
                        continue
                    here = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
                    if here != last:
                        if last and here[:2] != last[:2]:
                            lines.append("")
                        lines.append(word)
                        last = here
                    else:
                        lines[-1] += f" {word}"
                    weighted += float(data["conf"][i]) * len(word)
                    total += len(word)
                texts.append("\n".join(lines))
        except pytesseract.TesseractNotFoundError as exc:
            log.error("OCR failed: %s", exc)
            raise ApiError("Tesseract is not installed. See README.md", 500) from exc
        except Exception as exc:
            log.error("OCR failed", exc_info=exc)
            if "traineddata" in str(exc) or "loading language" in str(exc):
                raise ApiError(f"Language data for '{lang}' is not installed. See README.md", 500) from exc
            raise ApiError("OCR failed. The log has the details", 500) from exc
        finally:
            os.environ.pop("TESSDATA_PREFIX", None)
            if previous:
                os.environ["TESSDATA_PREFIX"] = previous
    text = texts[0] if len(texts) == 1 else "\n\n".join(f"--- Page {n} ---\n{t}" for n, t in enumerate(texts, 1))
    return {"raw_text": text, "confidence": round(weighted / total / 100, 3) if total else 0,
            "engine_used": "tesseract", "lang": lang}


# --- Metadata validation -----------------------------------------------------


def custom_values(data, definitions, existing):
    if not isinstance(data or {}, dict):
        raise ApiError("custom must be an object")
    values = dict(existing)  # keeps values whose field was later removed from the vocabulary
    for field in definitions:
        name, kind = field["name"], field["type"]
        if name not in (data or {}):
            continue
        value = data[name]
        if value is None or value == "":
            values.pop(name, None)
            continue
        if kind == "bool":
            if not isinstance(value, bool):
                raise ApiError(f"{name} must be yes or no")
        elif kind == "number":
            try:
                value = float(value)
                value = int(value) if value.is_integer() else value
            except (TypeError, ValueError, OverflowError):
                raise ApiError(f"{name} must be a number") from None
        elif kind == "date":
            value = date_value(value, name)
        else:
            value = text_value(value, name, 2000)
            if kind == "enum" and value not in field["options"] and value != existing.get(name):
                raise ApiError(f"{name} must be one of: {', '.join(field['options'])}")
        values[name] = value
    return values


def clean_metadata(con, data, existing=None):
    """Validate a payload. Fields that are missing from it keep their existing value."""
    meta, old = load_meta(con), existing or {}

    def pick(name, default=""):
        return data.get(name, old.get(name, default))

    doc = {}
    types = {t["key"]: t for t in meta["doc_types"]}
    doc["doc_type"] = pick("doc_type")
    if doc["doc_type"] not in types and doc["doc_type"] != old.get("doc_type"):
        raise ApiError("Unknown document type")
    doc["variant"] = text_value(pick("variant"), "Variant", 100)
    if doc["variant"] and not slug(doc["variant"]):
        raise ApiError("Variant needs at least one letter or digit")
    kind = types.get(doc["doc_type"])
    if kind and kind["multi_variant"] and not doc["variant"]:
        raise ApiError(f"{kind['label']} needs a variant, for example \"2025-01\" or \"Employer A\"")
    for name, allowed, default in (("person", meta["persons"], "self"),
                                   ("attestation", meta["attestations"], "original")):
        doc[name] = pick(name, default)
        if doc[name] not in allowed and doc[name] != old.get(name):
            raise ApiError(f"Unknown {name}")
    doc["use_for"] = " ".join(text_value(pick("use_for"), "Use for", 40).lower().split())
    target = pick("target", {}) or {}
    if not isinstance(target, dict):
        raise ApiError("target must be an object")
    doc["target"] = {"kind": target.get("kind") or "", "name": text_value(target.get("name"), "Target name")}
    if doc["target"]["kind"] and doc["target"]["kind"] not in meta["target_kinds"]:
        raise ApiError("Unknown target kind")
    doc["issuing_authority"] = text_value(pick("issuing_authority"), "Issuing authority")
    doc["issuing_country"] = text_value(pick("issuing_country"), "Issuing country")
    doc["issue_date"] = date_value(pick("issue_date"), "Issue date")
    doc["expiry_date"] = date_value(pick("expiry_date"), "Expiry date")
    if doc["issue_date"] and doc["expiry_date"] and doc["expiry_date"] < doc["issue_date"]:
        raise ApiError("Expiry date is before the issue date")
    doc["reference_numbers"] = pairs_value(pick("reference_numbers", {}), "Reference numbers")
    doc["scores"] = pairs_value(pick("scores", {}), "Scores")
    tags = pick("tags", [])
    if not isinstance(tags, list):
        raise ApiError("tags must be a list")
    doc["tags"] = list(dict.fromkeys(t for t in (text_value(t, "Tag", 60) for t in tags) if t))
    doc["custom"] = custom_values(data.get("custom"), meta["custom_fields_defined"], old.get("custom", {}))
    doc["notes"] = text_value(pick("notes"), "Notes", 20000)

    clash = con.execute("SELECT id FROM documents WHERE doc_type = ? AND person = ? AND variant_key = ?",
                        (doc["doc_type"], doc["person"], slug(doc["variant"]))).fetchone()
    if clash and clash["id"] != old.get("id"):
        label = kind["label"] if kind else doc["doc_type"]
        extra = f" \"{doc['variant']}\"" if doc["variant"] else ""
        raise ApiError(f"{doc['person']} already has {label}{extra}. Use a different variant, or replace that "
                       "record's file", 409)
    return doc


def clean_ocr(data, existing=None):
    if data is None and existing:
        return existing
    if not isinstance(data or {}, dict):
        raise ApiError("ocr must be an object")
    data = data or {}
    raw = data.get("raw_text") or ""
    if not isinstance(raw, str) or len(raw) > 5_000_000:
        raise ApiError("OCR text is too long")
    try:
        confidence = min(1.0, max(0.0, float(data.get("confidence") or 0)))
    except (TypeError, ValueError):
        raise ApiError("OCR confidence must be a number") from None
    return {"raw_text": raw, "confidence": confidence, "engine_used": text_value(data.get("engine_used"), "Engine", 40),
            "lang": text_value(data.get("lang"), "Language", 40), "approved": True, "approved_at": now()}


# --- Web app and request guard -----------------------------------------------

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD + 64 * 1024  # room for the multipart wrapper
app.json.ensure_ascii = False


@app.before_request
def guard():
    """Other websites open in the same browser must not be able to read or change anything here."""
    if request.host not in ALLOWED_HOSTS:
        raise ApiError("Forbidden", 403)
    origin = request.headers.get("Origin")
    if origin:
        if origin not in {f"http://{h}" for h in ALLOWED_HOSTS} | {EXTENSION_ORIGIN}:
            raise ApiError("Forbidden", 403)
        return
    if request.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
        opening_tab = request.headers.get("Sec-Fetch-Dest") == "document" and request.method == "GET"
        if not (opening_tab and request.path in ("/", "/ai")):
            raise ApiError("Forbidden", 403)


@app.after_request
def harden(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; frame-ancestors 'self'; base-uri 'none'; form-action 'self'")
    return response


@app.errorhandler(Exception)
def on_error(exc):
    if isinstance(exc, ApiError):
        return jsonify(error=str(exc)), exc.status
    if isinstance(exc, RequestEntityTooLarge):
        # Read the rest of a moderately large upload, or the browser sees a dropped connection, not this message.
        left = min(request.content_length or 0, 16 * MAX_UPLOAD)
        while left > 0 and (chunk := request.environ["wsgi.input"].read(min(left, 1 << 20))):
            left -= len(chunk)
        return jsonify(error="File is larger than 64 MB"), 400
    if isinstance(exc, HTTPException):
        return jsonify(error=exc.description), exc.code
    log.error("%s %s failed", request.method, request.path, exc_info=exc)
    return jsonify(error=f"Something went wrong: {type(exc).__name__}. The log has the details"), 500


def send_path(path):
    """Serve from memory so an open preview never locks a file that is about to be renamed."""
    if not path.is_file():
        raise ApiError("File not found", 404)
    kind = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".png": "image/png"}[path.suffix]
    return send_file(io.BytesIO(path.read_bytes()), mimetype=kind, download_name=path.name)


@app.get("/")
def index():
    return Response((RESOURCES / "index.html").read_text(encoding="utf-8"), mimetype="text/html")


@app.get("/ping")
def ping():
    return ok(app="private-filing-cabinet")


# --- Drafts ------------------------------------------------------------------


def draft_dir(draft_id):
    if not isinstance(draft_id, str) or not re.fullmatch(r"[0-9a-f]{12}", draft_id) \
            or not (TMP / draft_id / "meta.json").is_file():
        raise ApiError("Draft not found", 404)
    return TMP / draft_id


def read_draft(draft_id):
    return json.loads((draft_dir(draft_id) / "meta.json").read_text(encoding="utf-8"))


def receive_file(work):
    """Save and normalize the uploaded file into work/. Returns its details."""
    upload = request.files.get("file")
    if not upload or not upload.filename:
        raise ApiError("Choose a file first")
    name = re.split(r"[\\/]", upload.filename)[-1]
    ext = Path(name).suffix.lower()
    if ext not in UPLOAD_EXTENSIONS:
        raise ApiError("Unsupported file type. Use PDF, JPG or PNG")
    original = work / f"original{ext}"
    upload.save(original)
    if original.stat().st_size > MAX_UPLOAD:
        raise ApiError("File is larger than 64 MB")
    return {"original_name": name, **normalize(original, work)}


@app.post("/upload")
def upload():
    draft_id = new_id()
    work = TMP / draft_id
    work.mkdir()
    try:
        info = {"draft_id": draft_id, **receive_file(work), "uploaded_at": now()}
        info["rotations"] = [0] * info["n_pages"]
        (work / "meta.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return ok(**info)


@app.get("/drafts")
def drafts():
    found = [p for p in TMP.glob("*/original.*") if re.fullmatch(r"[0-9a-f]{12}", p.parent.name)
             and (p.parent / "meta.json").exists()]
    found.sort(key=lambda p: p.stat().st_mtime)  # upload order
    return ok(drafts=[read_draft(p.parent.name) for p in found])


@app.get("/draft/<draft_id>/image")
@app.get("/draft/<draft_id>/image/<int:page>")
def draft_image(draft_id, page=0):
    info = read_draft(draft_id)
    return send_path(draft_dir(draft_id) / "pages" / f"{page}.{info['image_ext']}")


@app.get("/draft/<draft_id>/pdf")
def draft_pdf(draft_id):
    return send_path(draft_dir(draft_id) / "doc.pdf")


@app.post("/rotate")
def rotate_draft():
    data = body()
    with FileSwap() as swap:
        work, info = draft_dir(data.get("draft_id")), read_draft(data.get("draft_id"))
        degrees, page = rotation_args(data, info["n_pages"])
        image = work / "pages" / f"{page}.{info['image_ext']}"
        new_pdf, new_image = rotate_files(work / "doc.pdf", image, page, degrees,
                                          info["source_format"] == "pdf", swap.backup)
        info["rotations"][page] = (info["rotations"][page] + degrees) % 360
        new_meta = swap.backup / "meta.json"
        new_meta.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        swap.move(new_pdf, work / "doc.pdf")
        swap.move(new_image, image)
        swap.move(new_meta, work / "meta.json")
    return ok(**info)


@app.post("/ocr")
def ocr_draft():
    data = body()
    work, info = draft_dir(data.get("draft_id")), read_draft(data.get("draft_id"))
    images = [work / "pages" / f"{n}.{info['image_ext']}" for n in range(info["n_pages"])]
    return ok(**run_ocr(images, data.get("lang", "eng"), data.get("engine") or "tesseract"))


@app.post("/approve")
def approve():
    data = body()
    with FileSwap() as swap:
        with db(write=True) as con:
            work, info = draft_dir(data.get("draft_id")), read_draft(data.get("draft_id"))
            doc = {"id": new_id(), **clean_metadata(con, data), "ocr": clean_ocr(data.get("ocr")),
                   "source_format": info["source_format"], "rotations": info["rotations"],
                   "uploaded_at": info["uploaded_at"], "verified_at": now()}
            stem, ext, count = make_stem(doc), info["image_ext"], info["n_pages"]
            pdf, pages = file_names(stem, ext, count)
            swap.move(work / "doc.pdf", STORAGE / pdf)
            for n, name in enumerate(pages):
                swap.move(work / "pages" / f"{n}.{ext}", STORAGE / name)
            doc["files"] = files_block(stem, ext, count)
            save_doc(con, doc, insert=True)
        shutil.rmtree(work, ignore_errors=True)
    return ok(document=doc)


@app.post("/discard")
def discard():
    with LOCK:
        shutil.rmtree(draft_dir(body().get("draft_id")))
    return ok()


# --- Records: search, edit, replace, delete ----------------------------------


def for_use(docs, use):
    """Answers "which CV?": a type that has documents marked for this use is narrowed to those documents."""
    if not use:
        return docs
    marked = {d["doc_type"] for d in docs if d["use_for"] == use}
    return [d for d in docs if d["use_for"] == use or d["doc_type"] not in marked]


def find_docs(con, query="", **filters):
    """Every word must appear somewhere in the record. Filters are exact."""
    labels = {t["key"]: t["label"] for t in load_meta(con)["doc_types"]}
    words = unicodedata.normalize("NFKC", query).casefold().split()
    found = []
    for doc in all_docs(con):
        if any(value and doc[name] != value for name, value in filters.items()):
            continue
        if words:
            parts = [doc["doc_type"], labels.get(doc["doc_type"], ""), doc["variant"], doc["use_for"], doc["person"],
                     doc["attestation"], doc["target"]["name"], doc["issuing_authority"], doc["issuing_country"],
                     doc["issue_date"], doc["expiry_date"], doc["notes"], doc["files"]["stem"],
                     doc["ocr"]["raw_text"], *doc["tags"]]
            for group in (doc["reference_numbers"], doc["scores"], doc["custom"]):
                parts += [f"{k} {v}" for k, v in group.items()]
            haystack = unicodedata.normalize("NFKC", "\n".join(parts)).casefold()
            if not all(word in haystack for word in words):
                continue
        found.append(doc)
    return found


def expiry_state(doc):
    if not doc["expiry_date"]:
        return None
    days = (date.fromisoformat(doc["expiry_date"]) - date.today()).days
    return {"days": days, "state": "expired" if days < 0 else "soon" if days <= EXPIRY_WARNING_DAYS else "ok"}


@app.get("/records")
def records():
    """Search results. The OCR text is left out to keep this small; /records/<id> has it."""
    args = request.args
    with db() as con:
        meta = load_meta(con)
        docs = find_docs(con, args.get("q", ""), doc_type=args.get("type"), person=args.get("person"),
                         attestation=args.get("attestation"), use_for=args.get("use"))
        everything = all_docs(con)
        waiting = waiting_counts(con)
    for doc in docs:
        doc["expiry"] = expiry_state(doc)
        del doc["ocr"]["raw_text"]
    states = [expiry_state(d)["state"] for d in everything if d["expiry_date"]]
    return ok(meta=meta, documents=docs, total=len(everything), waiting_counts=waiting,
              expired=states.count("expired"), expiring=states.count("soon"))


@app.get("/records/<doc_id>")
def record(doc_id):
    with db() as con:
        return ok(document=get_doc(con, doc_id))


IDENTITY = ("doc_type", "variant", "person", "attestation", "issue_date", "expiry_date")


@app.post("/records/<doc_id>/update")
def update_record(doc_id):
    data = body()
    with FileSwap() as swap, db(write=True) as con:
        old = get_doc(con, doc_id)
        doc = {**old, **clean_metadata(con, data, old), "ocr": clean_ocr(data.get("ocr"), old["ocr"]),
               "verified_at": now()}
        if any(doc[k] != old[k] for k in IDENTITY):
            files = old["files"]
            stem = make_stem(doc, files["stem"])
            if stem != files["stem"]:
                pdf, pages = file_names(stem, files["image_format"], files["n_pages"])
                for src, name in zip(doc_paths(old), [pdf, *pages]):
                    swap.move(src, STORAGE / name)
                doc["files"] = files_block(stem, files["image_format"], files["n_pages"])
        save_doc(con, doc)
    return ok(document=doc)


@app.post("/records/<doc_id>/re-ocr")
def re_ocr(doc_id):
    with db() as con:
        doc = get_doc(con, doc_id)
    return ok(**run_ocr(doc_paths(doc)[1:], body().get("lang", "eng")))


@app.post("/records/<doc_id>/rotate")
def rotate_record(doc_id):
    data = body()
    with FileSwap() as swap, db(write=True) as con:
        doc = get_doc(con, doc_id)
        files = doc["files"]
        degrees, page = rotation_args(data, files["n_pages"])
        pdf, image = STORAGE / files["pdf"]["filename"], STORAGE / files["images"][page]["filename"]
        new_pdf, new_image = rotate_files(pdf, image, page, degrees, doc["source_format"] == "pdf", swap.backup)
        swap.move(new_pdf, pdf)
        swap.move(new_image, image)
        doc["rotations"][page] = (doc["rotations"][page] + degrees) % 360
        doc["files"] = files_block(files["stem"], files["image_format"], files["n_pages"])
        save_doc(con, doc)
    return ok(document=doc)


@app.post("/records/<doc_id>/replace-file")
def replace_file(doc_id):
    with db() as con:
        get_doc(con, doc_id)
    work = TMP / f"replace_{new_id()}"
    work.mkdir()
    try:
        info = receive_file(work)
        with FileSwap() as swap, db(write=True) as con:
            doc = get_doc(con, doc_id)
            for path in doc_paths(doc):
                swap.remove(path)
            stem, ext, count = doc["files"]["stem"], info["image_ext"], info["n_pages"]
            pdf, pages = file_names(stem, ext, count)
            swap.move(work / "doc.pdf", STORAGE / pdf)
            for n, name in enumerate(pages):
                swap.move(work / "pages" / f"{n}.{ext}", STORAGE / name)
            doc.update(files=files_block(stem, ext, count), source_format=info["source_format"],
                       rotations=[0] * count)
            save_doc(con, doc)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return ok(document=doc)


@app.post("/records/<doc_id>/delete")
def delete_record(doc_id):
    with FileSwap() as swap, db(write=True) as con:
        doc = get_doc(con, doc_id)
        if request.args.get("delete_files") == "1":
            for path in doc_paths(doc):
                swap.remove(path)
        con.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    return ok()


# --- Vocabulary --------------------------------------------------------------


@app.post("/doc-types")
def doc_types():
    data = body()
    action, key = data.get("action"), text_value(data.get("key"), "Key", 40)
    with db(write=True) as con:
        current = con.execute("SELECT * FROM doc_types WHERE key = ?", (key,)).fetchone()
        if action == "remove":
            if not current:
                raise ApiError("Unknown document type", 404)
            if current["builtin"]:
                raise ApiError("Built-in types cannot be removed")
            con.execute("DELETE FROM doc_types WHERE key = ?", (key,))
        elif action in ("add", "update"):
            label = text_value(data.get("label"), "Label", 80)
            if not label:
                raise ApiError("Label is required")
            if data.get("category") not in load_meta(con)["categories"]:
                raise ApiError("Unknown category")
            values = (label, data["category"], bool(data.get("multi_variant")), key)
            if action == "add":
                if not re.fullmatch(r"[a-z0-9]+(_[a-z0-9]+)*", key):
                    raise ApiError("Key may use only a-z, 0-9 and single underscores")
                if current:
                    raise ApiError("That document type already exists", 409)
                con.execute("INSERT INTO doc_types (label, category, multi_variant, key) VALUES (?, ?, ?, ?)", values)
            else:
                if not current:
                    raise ApiError("Unknown document type", 404)
                con.execute("UPDATE doc_types SET label = ?, category = ?, multi_variant = ? WHERE key = ?", values)
        else:
            raise ApiError("Unknown action")
        return ok(meta=load_meta(con))


@app.post("/custom-field")
def custom_field():
    data = body()
    action, name = data.get("action"), text_value(data.get("name"), "Name", 60)
    with db(write=True) as con:
        exists = con.execute("SELECT 1 FROM custom_fields WHERE name = ?", (name,)).fetchone()
        if action == "remove":
            if not exists:
                raise ApiError("Unknown custom field", 404)
            con.execute("DELETE FROM custom_fields WHERE name = ?", (name,))
        elif action == "add":
            if not name:
                raise ApiError("Name is required")
            if exists:
                raise ApiError("That custom field already exists", 409)
            if data.get("type") not in FIELD_TYPES:
                raise ApiError("Unknown field type")
            options = data.get("options") or []
            if not isinstance(options, list):
                raise ApiError("options must be a list")
            options = list(dict.fromkeys(o for o in (text_value(o, "Option", 80) for o in options) if o))
            if data["type"] == "enum" and not options:
                raise ApiError("An enum field needs at least one option")
            con.execute("INSERT INTO custom_fields VALUES (?, ?, ?)",
                        (name, data["type"], json.dumps(options if data["type"] == "enum" else [])))
        else:
            raise ApiError("Unknown action")
        return ok(meta=load_meta(con))


@app.post("/persons")
def persons():
    data = body()
    action, name = data.get("action"), text_value(data.get("name"), "Name", 40)
    with db(write=True) as con:
        people = load_meta(con)["persons"]
        if action == "add":
            if not slug(name):
                raise ApiError("Name needs at least one letter or digit")
            if slug(name) in {slug(p) for p in people}:
                raise ApiError("That person already exists", 409)
            people.append(name)
        elif action == "remove":
            if name not in people:
                raise ApiError("Unknown person", 404)
            if name == "self":
                raise ApiError("\"self\" cannot be removed")
            if con.execute("SELECT 1 FROM documents WHERE person = ? UNION SELECT 1 FROM facts WHERE person = ?"
                           " UNION SELECT 1 FROM sections WHERE person = ?", (name, name, name)).fetchone():
                raise ApiError(f"{name} still has documents or profile details", 409)
            con.execute("DELETE FROM asked_fields WHERE person = ?", (name,))
            people.remove(name)
        else:
            raise ApiError("Unknown action")
        con.execute("UPDATE meta SET value = ? WHERE key = 'persons'", (json.dumps(people, ensure_ascii=False),))
        return ok(meta=load_meta(con))


# --- Profile: the facts that fill forms --------------------------------------


def document_facts(con, person, labels):
    """Facts read from a person's documents: reference numbers, scores, issue and expiry dates."""
    facts = {}
    for doc in all_docs(con):
        if doc["person"] != person:
            continue
        kind = doc["doc_type"]
        base = "_".join(filter(None, [kind, fact_key(doc["variant"])]))
        title = " ".join(filter(None, [labels.get(kind, humanize(kind)), doc["variant"]]))

        def add(key, label, value, private):
            if value:
                facts.setdefault(key, {"key": key, "label": label, "value": str(value), "private": private,
                                       "source": title})

        for name, value in doc["reference_numbers"].items():
            key = fact_key(name)
            if kind in ID_DOCUMENTS and not doc["variant"] and key.removeprefix(f"{kind}_") in GENERIC_NUMBER_KEYS:
                key = f"{kind}_number"
            elif not key.startswith(base):
                key = f"{base}_{key}"
            add(key, PRESET_BY_KEY[key][1] if key in PRESET_BY_KEY else f"{title} {name.replace('_', ' ')}",
                value, True)
        for name, value in doc["scores"].items():
            add(f"{base}_{fact_key(name)}", f"{title} {name.replace('_', ' ')}", value, False)
        for part in ("issue_date", "expiry_date"):
            add(f"{base}_{part}", f"{title} {part.replace('_', ' ')}", doc[part], False)
    return facts


def stored_facts(con, person):
    return [{**dict(r), "private": bool(r["private"])} for r in con.execute(
        "SELECT key, label, value, private FROM facts WHERE person = ? ORDER BY position", (person,))]


def stored_sections(con, person):
    """Long texts that are not form fields, such as a transcript or work history."""
    return [{**dict(r), "private": bool(r["private"])} for r in con.execute(
        "SELECT title, body, private FROM sections WHERE person = ? ORDER BY position", (person,))]


def all_facts(con, person):
    """The profile first, then whatever the documents add. A typed profile value always wins."""
    labels = {t["key"]: t["label"] for t in load_meta(con)["doc_types"]}
    facts = {f["key"]: {**f, "source": "profile"} for f in stored_facts(con, person)}
    for key, fact in document_facts(con, person, labels).items():
        facts.setdefault(key, fact)
    return facts


# Form fields the extension had no answer for. A row stays after it is answered: its signatures are how the
# extension knows that the same question on another form has the same answer.


def asked_fields(con, person):
    return {r["key"]: {"key": r["key"], "label": r["label"], "options": json.loads(r["options"]), "site": r["site"],
                       "signatures": json.loads(r["signatures"]), "dismissed": bool(r["dismissed"])}
            for r in con.execute("SELECT * FROM asked_fields WHERE person = ? ORDER BY rowid", (person,))}


def waiting_fields(con, person):
    answered = all_facts(con, person)
    return [a for a in asked_fields(con, person).values() if not a["dismissed"] and a["key"] not in answered]


def waiting_counts(con):
    people = [r[0] for r in con.execute("SELECT DISTINCT person FROM asked_fields WHERE dismissed = 0")]
    counts = {person: len(waiting_fields(con, person)) for person in people}
    return {person: count for person, count in counts.items() if count}


def check_person(con, person):
    if person not in load_meta(con)["persons"]:
        raise ApiError("Unknown person", 404)
    return person


@app.get("/facts")
def get_facts():
    with db() as con:
        person = check_person(con, request.args.get("person", "self"))
        labels = {t["key"]: t["label"] for t in load_meta(con)["doc_types"]}
        return ok(person=person, facts=stored_facts(con, person),
                  sections=stored_sections(con, person),
                  waiting=waiting_fields(con, person), waiting_counts=waiting_counts(con),
                  asked=list(asked_fields(con, person)),
                  from_documents=list(document_facts(con, person, labels).values()),
                  presets=[{"key": k, "label": label, "group": group, "private": bool(private)}
                           for k, label, group, private, _ in FACT_PRESETS])


def clean_sections(data):
    items = data.get("sections")
    if items is None:
        return None
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise ApiError("sections must be a list of objects")
    rows = {}
    for item in items:
        title = " ".join(text_value(item.get("title"), "Section title", 80).split())
        body_text = text_value(item.get("body"), title or "Section", 100_000).replace("\r\n", "\n")
        if not title and not body_text:
            continue
        if not title or not body_text:
            raise ApiError(f"The section \"{title}\" has no text" if title else "Every section needs a title")
        if title.casefold() in rows:
            raise ApiError(f"The section \"{title}\" is listed twice")
        rows[title.casefold()] = (data.get("person"), title, body_text, bool(item.get("private")), len(rows))
    return list(rows.values())


@app.post("/facts")
def save_facts():
    """Replace one person's whole profile with the submitted lists. Sections stay as they are if not sent."""
    data = body()
    if not isinstance(data.get("facts"), list):
        raise ApiError("facts must be a list")
    rows = {}
    for item in data["facts"]:
        if not isinstance(item, dict):
            raise ApiError("Each fact must be an object")
        label = text_value(item.get("label"), "Label", 200)
        value = text_value(item.get("value"), label or "Value", 2000)
        key = fact_key(text_value(item.get("key"), "Key", 80) or label)
        if not value:
            continue
        if not key:
            raise ApiError("Every detail needs a name")
        if key in rows:
            raise ApiError(f"\"{label or key}\" is listed twice")
        rows[key] = (data.get("person"), key, label or humanize(key), value, bool(item.get("private")), len(rows))
    sections = clean_sections(data)
    with db(write=True) as con:
        check_person(con, data.get("person"))
        if sections is not None:
            con.execute("DELETE FROM sections WHERE person = ?", (data["person"],))
            con.executemany("INSERT INTO sections VALUES (?, ?, ?, ?, ?)", sections)
        con.execute("DELETE FROM facts WHERE person = ?", (data["person"],))
        con.executemany("INSERT INTO facts VALUES (?, ?, ?, ?, ?, ?)", rows.values())
        return ok(facts=stored_facts(con, data["person"]), sections=stored_sections(con, data["person"]))


@app.post("/asked")
def save_asked():
    """The extension reports form fields it has no detail for. Only the question is stored, never what was typed."""
    data = body()
    items = data.get("fields")
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items) or len(items) > 300:
        raise ApiError("fields must be a list of up to 300 objects")
    site = text_value(data.get("site"), "Site", 260)
    with db(write=True) as con:
        person = check_person(con, data.get("person"))
        asked, facts = asked_fields(con, person), all_facts(con, person)
        for item in items:
            label = " ".join(str(item.get("label") or "").split())[:200].strip()
            signature = text_value(item.get("signature"), "Signature", 400)
            options = item.get("options") or []
            if not label or not signature or not isinstance(options, list):
                raise ApiError("Every field needs a label, a signature and a list of options")
            options = list(dict.fromkeys(" ".join(str(o).split())[:120] for o in options[:300] if str(o).strip()))
            key = item.get("key")
            if key not in asked and key not in PRESET_BY_KEY:  # otherwise the extension recognised the question
                key = next((a["key"] for a in asked.values() if signature in a["signatures"]), None)
            if not key:
                base = key = fact_key(label)[:60].strip("_") or "field"
                number = 2
                while key in asked or key in facts or key in PRESET_BY_KEY:
                    key, number = f"{base}_{number}", number + 1
            row = asked.setdefault(key, {"key": key, "label": PRESET_BY_KEY[key][1] if key in PRESET_BY_KEY else label,
                                         "options": [], "site": site, "signatures": []})
            row["options"] = row["options"] or options
            if signature not in row["signatures"]:
                row["signatures"] = [*row["signatures"], signature][-50:]
            row["dismissed"] = False
            con.execute("INSERT INTO asked_fields VALUES (?, ?, ?, ?, ?, ?, 0) ON CONFLICT (person, key) DO UPDATE SET "
                        "options = excluded.options, signatures = excluded.signatures, dismissed = 0",
                        (person, key, row["label"], json.dumps(row["options"], ensure_ascii=False), row["site"],
                         json.dumps(row["signatures"], ensure_ascii=False)))
        return ok(waiting=len(waiting_fields(con, person)))


@app.post("/asked/dismiss")
def dismiss_asked():
    """Not needed. The row is kept so that the extension does not offer it again."""
    data = body()
    with db(write=True) as con:
        person = check_person(con, data.get("person"))
        if not con.execute("UPDATE asked_fields SET dismissed = 1 WHERE person = ? AND key = ?",
                           (person, text_value(data.get("key"), "Key", 80))).rowcount:
            raise ApiError("That field is no longer on the list", 404)
        return ok(waiting_counts=waiting_counts(con))


# --- Form filling: the extension and Claude ----------------------------------


@app.get("/api/fill")
def fill_data():
    """Everything the browser extension needs for one person."""
    with db() as con:
        meta = load_meta(con)
        person = check_person(con, request.args.get("person", "self"))
        facts = all_facts(con, person)
        asked = asked_fields(con, person)
        docs = [d for d in all_docs(con) if d["person"] == person]

    def value(key):
        return facts[key]["value"] if key in facts else ""

    full_name = " ".join(filter(None, map(value, ("given_name", "middle_name", "surname"))))
    address = ", ".join(filter(None, map(value, ("address_line1", "address_line2", "city", "state",
                                                 "postal_code", "country"))))
    for key, label, text, parts in (
            ("full_name", "Full name", full_name, ("given_name", "middle_name", "surname")),
            ("full_address", "Full address", address, ("address_line1", "address_line2", "city", "state"))):
        if text and key not in facts:
            private = any(facts[p]["private"] for p in parts if p in facts)
            facts[key] = {"key": key, "label": label, "value": text, "private": private, "source": "profile"}
    aliases = {"full_address": ["address", "present address", "current address", "mailing address", "postal address"]}
    # Questions without an answer yet: empty profile details, and fields saved from earlier forms.
    blanks = {p[0]: {"key": p[0], "label": p[1], "state": "empty"} for p in FACT_PRESETS if p[0] not in facts}
    for key, row in asked.items():
        if key not in facts:
            blanks[key] = {"key": key, "label": row["label"], "state": "dismissed" if row["dismissed"] else "waiting"}
    for fact in [*facts.values(), *blanks.values()]:
        preset = PRESET_BY_KEY.get(fact["key"])
        fact["signatures"] = asked[fact["key"]]["signatures"] if fact["key"] in asked else []
        fact["asked"] = fact["key"] in asked and not preset
        fact["aliases"] = [fact["key"].replace("_", " "), fact["label"],
                           *(preset[4] if preset else aliases.get(fact["key"], []))]
    labels = {t["key"]: t["label"] for t in meta["doc_types"]}
    return ok(person=person, persons=meta["persons"], uses=meta["uses"], facts=list(facts.values()),
              blanks=[{**b, "value": ""} for b in blanks.values()], documents=[
        {"label": " ".join(filter(None, [labels.get(d["doc_type"], d["doc_type"]), d["variant"]])),
         "doc_type": d["doc_type"], "variant": d["variant"], "use_for": d["use_for"], "pdf": d["files"]["pdf"], "images": d["files"]["images"]} for d in docs])


@app.get("/ai")
def ai_view():
    """A short plain-text view for an AI assistant. Private values are named but never shown."""
    use = request.args.get("use", "").strip().lower()
    terms = [t.strip().casefold() for t in request.args.get("q", "").split(",") if t.strip()]

    def wanted(*texts):
        return not terms or any(all(w in " ".join(texts).casefold() for w in t.split()) for t in terms)

    with db() as con:
        people = load_meta(con)["persons"]
        person = check_person(con, request.args.get("person", "self"))
        stored = {f["key"] for f in stored_facts(con, person)}
        facts = all_facts(con, person).values()
        sections = stored_sections(con, person)
        docs = [d for d in all_docs(con) if d["person"] == person]
        active = {r[0] for r in con.execute("SELECT person FROM facts UNION SELECT person FROM documents"
                                          " UNION SELECT person FROM sections")}
    one_line = re.compile(r"\s*[\r\n]+\s*")
    others = [p for p in people if p in active and p != person]
    lines = [f"person: {person}" + (f" (others: {', '.join(others)}; use ?person=)" if others else ""),
             "[private] = value withheld; the user fills it with the Filing Cabinet extension.",
             "Narrow with ?q=email,phone,passport and ?use=scholarship (picks the right CV or letter for that use).", ""]
    for fact in facts:
        repeated = fact["key"] not in stored and fact["key"].endswith(("_issue_date", "_expiry_date"))
        if not repeated and wanted(fact["key"].replace("_", " "), fact["key"], fact["label"]):
            value = "[private]" if fact["private"] else one_line.sub(", ", fact["value"])
            lines.append(f"{fact['key']}: {value}")
    if terms:
        for section in sections:
            if wanted(section["title"]):
                lines += ["", f"## {section['title']}", "[private]" if section["private"] else section["body"]]
    elif sections:  # long texts cost tokens, so name them and leave out their content
        lines += ["", "sections (read one with ?q=title): " + "; ".join(s["title"] for s in sections)]
    shown = for_use([d for d in docs if wanted(d["doc_type"].replace("_", " "), d["doc_type"], d["variant"],
                                               d["use_for"], *d["tags"])], use)
    if len(shown) > 15 and not terms:  # a long list costs tokens, so name the documents and leave out their files
        lines += ["", "documents as type: variant [use]. For file names add ?q=resume_cv,passport"]
        groups = {}
        for d in shown:
            name = d["variant"] or "(main)"
            groups.setdefault(d["doc_type"], []).append(name + (f" [{d['use_for']}]" if d["use_for"] else ""))
        lines += [f"{kind}: {'; '.join(names)}" for kind, names in groups.items()]
    elif shown:
        lines += ["", f"documents in {STORAGE} (type | variant | use | issued | expires | file)"]
        for d in shown:
            lines.append(" | ".join([d["doc_type"], d["variant"] or "-", d["use_for"] or "-", d["issue_date"] or "-",
                                     d["expiry_date"] or "-",
                                     f"{d['files']['stem']}.pdf/.{d['files']['image_format']}"]))
    return Response("\n".join(lines) + "\n", mimetype="text/plain")


# --- Files and export --------------------------------------------------------


@app.get("/storage/<filename>")
def stored_file(filename):
    path = STORAGE / filename
    if path.parent != STORAGE or Path(filename).name != filename or path.suffix not in (".pdf", ".jpg", ".png"):
        raise ApiError("File not found", 404)
    return send_path(path)


def ledger(con):
    facts = [{**dict(r), "private": bool(r["private"])} for r in
             con.execute("SELECT person, key, label, value, private FROM facts ORDER BY person, position")]
    sections = [{**dict(r), "private": bool(r["private"])} for r in
                con.execute("SELECT person, title, body, private FROM sections ORDER BY person, position")]
    asked = [{"person": p, **row} for p in load_meta(con)["persons"] for row in asked_fields(con, p).values()]
    return {"meta": load_meta(con), "facts": facts, "sections": sections, "asked_fields": asked,
            "documents": all_docs(con)}


@app.get("/export/text")
def export_text():
    """Everything about one person as a text file. It is for the user, so private values are included."""
    with db() as con:
        person = check_person(con, request.args.get("person", "self"))
        labels = {t["key"]: t["label"] for t in load_meta(con)["doc_types"]}
        facts = all_facts(con, person)
        sections = stored_sections(con, person)
        docs = [d for d in all_docs(con) if d["person"] == person]
    groups = {}
    for key, _, group, *_ in FACT_PRESETS:
        if key in facts:
            groups.setdefault(group, []).append(facts[key])
    other = [f for f in facts.values() if f["key"] not in PRESET_BY_KEY]

    def fact_lines(items):
        return "\n".join(f"- {f['label']}: {re.sub(r'[ ]*[\r\n]+[ ]*', ', ', f['value'])}" for f in items)

    parts = [(group, fact_lines(items)) for group, items in groups.items()]
    parts += [(s["title"], s["body"]) for s in sections]
    if other:
        parts.append(("Other details", fact_lines(other)))
    if docs:
        parts.append(("Saved documents", "\n".join(
            "- " + " | ".join(filter(None, [labels.get(d["doc_type"], humanize(d["doc_type"])), d["variant"],
                                            d["use_for"] and f"use for: {d['use_for']}", d["files"]["pdf"]["filename"]]))
            for d in docs)))
    title = facts["full_name"]["value"] if "full_name" in facts else humanize(person)
    text = f"# {title}\n\nSaved on {now()[:10]}\n" + "".join(
        f"\n---\n\n## {number}. {name}\n\n{text}\n" for number, (name, text) in enumerate(parts, 1))
    return send_file(io.BytesIO(text.encode("utf-8")), mimetype="text/plain", as_attachment=True,
                     download_name=f"{person}_information.txt")


def ledger_bytes(con):
    return json.dumps(ledger(con), ensure_ascii=False, indent=2).encode("utf-8")


@app.get("/export/json")
def export_json():
    with db() as con:
        return send_file(io.BytesIO(ledger_bytes(con)), mimetype="application/json", as_attachment=True,
                         download_name="records.json")


@app.get("/export/zip")
def export_zip():
    """A full backup: unzip it next to app.py to restore. Files of removed records are left out."""
    out = tempfile.TemporaryFile(dir=TMP)
    with LOCK, db() as con, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("records.json", ledger_bytes(con))
        snapshot = TMP / f"export_{new_id()}.db"
        try:
            copy = sqlite3.connect(snapshot)
            con.backup(copy)
            copy.close()
            archive.write(snapshot, "cabinet.db")
        finally:
            snapshot.unlink(missing_ok=True)
        for doc in all_docs(con):
            for path in doc_paths(doc):
                if path.exists():
                    archive.write(path, f"storage/{path.name}", zipfile.ZIP_STORED)
                else:
                    log.error("Export: %s is missing from storage", path.name)
    out.seek(0)
    return send_file(out, mimetype="application/zip", as_attachment=True, download_name="documents.zip")


# --- Start and stop ----------------------------------------------------------


@app.post("/quit")
def quit_app():
    def stop():
        with LOCK:  # never stop in the middle of a write
            os._exit(0)

    threading.Timer(0.4, stop).start()
    return ok()


def already_running():
    try:
        with urllib.request.urlopen(f"{BASE_URL}/ping", timeout=2) as reply:
            return json.load(reply).get("app") == "private-filing-cabinet"
    except (OSError, ValueError, AttributeError):
        return False


def port_in_use():
    import socket
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex((HOST, PORT)) == 0


def fail(message):
    log.error(message)
    if sys.platform == "win32" and (FROZEN or Path(sys.executable).stem.lower() == "pythonw"):
        ctypes.windll.user32.MessageBoxW(0, message, "Private Filing Cabinet", 0x10)
    sys.exit(1)


def main():
    if sys.stderr is None:  # pythonw has no console, so messages go to a file instead
        sys.stdout = sys.stderr = open(HOME / "cabinet.log", "w", encoding="utf-8", buffering=1)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    debug = os.environ.get("FLASK_DEBUG") == "1"
    open_browser = os.environ.get("CABINET_NO_BROWSER") != "1"
    reloaded = os.environ.get("WERKZEUG_RUN_MAIN") == "true"

    if not reloaded and port_in_use():
        if already_running():
            log.info("Already running at %s", BASE_URL)
            if open_browser:
                webbrowser.open(BASE_URL)
            return
        fail(f"Another program is using port {PORT}. Close it and start again.")

    find_tesseract()
    init_storage()
    if open_browser and not reloaded:
        threading.Timer(1.0, lambda: webbrowser.open(BASE_URL)).start()
    log.info("Private Filing Cabinet is running at %s", BASE_URL)
    app.run(HOST, PORT, debug=debug, threaded=True)


if __name__ == "__main__":
    main()
