"""Run with: python -m pytest tests"""
import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

os.environ["CABINET_HOME"] = tempfile.mkdtemp(prefix="cabinet_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app as cabinet  # noqa: E402

cabinet.find_tesseract()


@pytest.fixture
def c(tmp_path, monkeypatch):
    monkeypatch.setattr(cabinet, "HOME", tmp_path)
    monkeypatch.setattr(cabinet, "DB_PATH", tmp_path / "cabinet.db")
    monkeypatch.setattr(cabinet, "STORAGE", tmp_path / "storage")
    monkeypatch.setattr(cabinet, "TMP", tmp_path / "storage" / "_tmp")
    cabinet.init_storage()
    client = cabinet.app.test_client()
    cabinet.app.config["SERVER_NAME"] = None
    real_open = client.open
    client.open = lambda *a, **k: real_open(*a, **{"base_url": "http://127.0.0.1:5000", **k})
    client.home = tmp_path
    return client


def picture(text="PASSPORT", size=(900, 500), fmt="JPEG", **kw):
    img = Image.new("RGB", size, "white")
    ImageDraw.Draw(img).text((60, 60), text, fill="black", font=ImageFont.load_default(60))
    out = io.BytesIO()
    img.save(out, fmt, **kw)
    return out.getvalue()


def pdf(*texts):
    pages = [Image.open(io.BytesIO(picture(t, (1240, 1754)))) for t in texts]
    out = io.BytesIO()
    pages[0].save(out, "PDF", save_all=True, append_images=pages[1:], resolution=150)
    return out.getvalue()


def post(c, url, status=200, **data):
    r = c.post(url, json=data)
    assert r.status_code == status, r.get_json()
    return r.get_json()


def upload(c, data=None, name="scan.jpg", status=200, url="/upload"):
    r = c.post(url, data={"file": (io.BytesIO(data if data is not None else picture()), name)})
    assert r.status_code == status, r.get_json()
    return r.get_json()


def approve(c, data=None, name="scan.jpg", status=200, **meta):
    draft = upload(c, data, name)["draft_id"]
    return post(c, "/approve", status, draft_id=draft, **{"doc_type": "passport", **meta}).get("document")


def stored(c):
    return sorted(p.name for p in (c.home / "storage").iterdir() if p.is_file())


def leftovers(c):
    return [p.name for p in (c.home / "storage" / "_tmp").iterdir()]


def test_pdf_upload_keeps_every_page(c):
    d = upload(c, pdf("ONE", "TWO", "THREE"), "a.pdf")
    assert (d["n_pages"], d["source_format"], d["image_ext"]) == (3, "pdf", "jpg")
    assert c.get(f"/draft/{d['draft_id']}/image/2").mimetype == "image/jpeg"
    assert c.get(f"/draft/{d['draft_id']}/pdf").data[:5] == b"%PDF-"
    assert c.get("/records").get_json()["documents"] == [] and stored(c) == []
    doc = post(c, "/approve", draft_id=d["draft_id"], doc_type="passport", issue_date="2020-01-02",
               expiry_date="2030-01-01")["document"]
    stem = "PASSPORT_SELF_ORIGINAL_2020-01-02_exp-2030-01-01"
    assert doc["files"]["stem"] == stem
    assert stored(c) == sorted([f"{stem}.pdf", f"{stem}.jpg", f"{stem}_p2.jpg", f"{stem}_p3.jpg"])
    assert leftovers(c) == []


def test_png_stays_png_and_content_beats_extension(c):
    d = upload(c, picture(fmt="PNG"), "really_png.jpg")
    assert d["image_ext"] == "png"
    assert c.get(f"/draft/{d['draft_id']}/pdf").data[:5] == b"%PDF-"


def test_phone_photo_orientation_flag_is_applied(c):
    exif = Image.Exif()
    exif[0x0112] = 6
    d = upload(c, picture(exif=exif), "phone.jpg")
    img = Image.open(io.BytesIO(c.get(f"/draft/{d['draft_id']}/image").data))
    assert img.size == (500, 900) and img.getexif().get(0x0112, 1) == 1


@pytest.mark.parametrize("data,name", [(b"hello", "a.docx"), (b"hello", "a.pdf"), (b"", "a.jpg"),
                                       (b"%PDF-1.4 junk", "b.pdf")])
def test_bad_uploads_are_refused_and_leave_nothing(c, data, name):
    assert "error" in upload(c, data, name, status=400)
    assert leftovers(c) == []


def test_oversize_upload(c):
    assert "64 MB" in upload(c, b"x" * (65 * 1024 * 1024), "big.pdf", status=400)["error"]


@pytest.mark.parametrize("data,name", [(None, "a.jpg"), (pdf("ONE", "TWO"), "a.pdf")])
def test_rotate_draft_and_record(c, data, name):
    d = upload(c, data, name)
    page = d["n_pages"] - 1

    def sizes(image_url, pdf_url):
        img = Image.open(io.BytesIO(c.get(image_url).data)).size
        doc = cabinet.pdfium.PdfDocument(c.get(pdf_url).data)
        return img[0] > img[1], doc[page].get_width() > doc[page].get_height()

    draft = f"/draft/{d['draft_id']}"
    before = sizes(f"{draft}/image/{page}", f"{draft}/pdf")
    assert before[0] == before[1]
    post(c, "/rotate", draft_id=d["draft_id"], degrees=90, page=page)
    after = sizes(f"{draft}/image/{page}", f"{draft}/pdf")
    assert after == (not before[0], not before[1])
    doc = post(c, "/approve", draft_id=d["draft_id"], doc_type="passport")["document"]
    assert doc["rotations"][page] == 90
    doc = post(c, f"/records/{doc['id']}/rotate", degrees=-90, page=page)["document"]
    assert doc["rotations"][page] == 0
    f = doc["files"]
    assert sizes(f"/storage/{f['images'][page]['filename']}", f"/storage/{f['pdf']['filename']}") == before
    post(c, f"/records/{doc['id']}/rotate", 400, degrees=45, page=0)
    post(c, f"/records/{doc['id']}/rotate", 400, degrees=90, page=9)
    assert leftovers(c) == []


def test_rotation_keeps_pdf_text_layer(c):
    content = b"BT /F1 24 Tf 72 700 Td (Selectable words) Tj ET"
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
            b"<</Length %d>>stream\n%s\nendstream" % (len(content), content),
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    raw, offsets = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        offsets.append(len(raw))
        raw += b"%d 0 obj%s endobj\n" % (n, o)
    xref = len(raw)
    raw += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    raw += b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % xref
    d = upload(c, raw, "digital.pdf")
    post(c, "/rotate", draft_id=d["draft_id"], degrees=90, page=0)
    out = cabinet.pdfium.PdfDocument(c.get(f"/draft/{d['draft_id']}/pdf").data)
    assert "Selectable words" in out[0].get_textpage().get_text_range()


def test_ocr_reads_all_pages_and_saves_nothing(c):
    d = upload(c, pdf("HELLO", "WORLD"), "a.pdf")
    r = post(c, "/ocr", draft_id=d["draft_id"], lang="eng")
    assert "HELLO" in r["raw_text"] and "WORLD" in r["raw_text"] and r["confidence"] > 0.7
    doc = post(c, "/approve", draft_id=d["draft_id"], doc_type="passport",
               ocr={**r, "raw_text": "edited text"})["document"]
    assert post(c, f"/records/{doc['id']}/re-ocr", lang="ben+eng")["raw_text"]
    assert c.get(f"/records/{doc['id']}").get_json()["document"]["ocr"]["raw_text"] == "edited text"
    post(c, "/ocr", 404, draft_id="../../../etc", lang="eng")
    post(c, f"/records/{doc['id']}/re-ocr", 400, lang="eng --psm 0")


def test_variant_and_uniqueness_rules(c):
    assert approve(c, doc_type="reference_letter", status=400) is None
    assert approve(c, doc_type="reference_letter", variant="!!!", status=400) is None
    a = approve(c, doc_type="reference_letter", variant="Employer A")
    assert a["files"]["stem"] == "REFERENCE_LETTER_EMPLOYER-A_SELF_ORIGINAL_UNDATED"
    assert approve(c, doc_type="reference_letter", variant="employer a", status=409) is None
    b = approve(c, doc_type="reference_letter", variant="Employer B")
    post(c, f"/records/{b['id']}/update", 409, variant="Employer A")
    approve(c)
    approve(c, person="father")  # two people may hold the same type
    assert approve(c, status=409) is None
    assert approve(c, doc_type="nope", status=400) is None


def test_bangla_variant_keeps_vowel_signs(c):
    doc = approve(c, doc_type="other", variant="জন্ম সনদ")
    assert doc["files"]["stem"] == "OTHER_জন্ম-সনদ_SELF_ORIGINAL_UNDATED"
    assert c.get(f"/storage/{doc['files']['pdf']['filename']}").status_code == 200


def test_edit_renames_all_files(c):
    doc = approve(c, pdf("A", "B"), "a.pdf", notes="keep me")
    new = post(c, f"/records/{doc['id']}/update", doc_type="national_id")["document"]
    assert new["notes"] == "keep me"
    stem = "NATIONAL_ID_SELF_ORIGINAL_UNDATED"
    assert stored(c) == sorted([f"{stem}.pdf", f"{stem}.jpg", f"{stem}_p2.jpg"])
    same = post(c, f"/records/{doc['id']}/update", notes="x")["document"]
    assert same["files"]["stem"] == stem


@pytest.mark.parametrize("fail_at", [1, 2, 3])
def test_failed_rename_rolls_back(c, monkeypatch, fail_at):
    doc = approve(c, pdf("A", "B"), "a.pdf")
    before, real, calls = stored(c), cabinet.move_file, []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) == fail_at:
            raise OSError("disk error")
        real(src, dst)

    monkeypatch.setattr(cabinet, "move_file", flaky)
    post(c, f"/records/{doc['id']}/update", 500, doc_type="national_id")
    assert stored(c) == before
    assert c.get(f"/records/{doc['id']}").get_json()["document"]["doc_type"] == "passport"
    assert leftovers(c) == []


def test_failed_database_write_rolls_back_files(c, monkeypatch):
    doc = approve(c)
    before = {n: (c.home / "storage" / n).read_bytes() for n in stored(c)}

    def broken(*a, **k):
        raise cabinet.sqlite3.OperationalError("disk full")

    monkeypatch.setattr(cabinet, "save_doc", broken)
    upload(c, picture("NEW", fmt="PNG"), "n.png", status=500, url=f"/records/{doc['id']}/replace-file")
    post(c, f"/records/{doc['id']}/rotate", 500, degrees=90, page=0)
    assert {n: (c.home / "storage" / n).read_bytes() for n in stored(c)} == before
    draft = upload(c)["draft_id"]
    post(c, "/approve", 500, draft_id=draft, doc_type="deed")
    assert stored(c) == sorted(before)
    assert c.get(f"/draft/{draft}/pdf").status_code == 200  # the draft survives a failed save


def test_replace_keeps_stem_and_removes_old_images(c):
    doc = approve(c, pdf("A", "B"), "a.pdf")
    stem = doc["files"]["stem"]
    new = upload(c, picture(fmt="PNG"), "n.png", url=f"/records/{doc['id']}/replace-file")["document"]
    assert new["files"]["stem"] == stem and new["rotations"] == [0]
    assert stored(c) == sorted([f"{stem}.pdf", f"{stem}.png"])
    upload(c, b"junk", "n.png", status=400, url=f"/records/{doc['id']}/replace-file")
    assert stored(c) == sorted([f"{stem}.pdf", f"{stem}.png"]) and leftovers(c) == []


def test_delete_record_only_then_collision_suffix(c):
    doc = approve(c)
    post(c, f"/records/{doc['id']}/delete")
    assert len(stored(c)) == 2
    again = approve(c)
    assert again["files"]["stem"] == doc["files"]["stem"] + "_v2"
    names = zipfile.ZipFile(io.BytesIO(c.get("/export/zip").data)).namelist()
    assert sorted(names) == sorted(["records.json", "cabinet.db", f"storage/{again['files']['stem']}.pdf",
                                    f"storage/{again['files']['stem']}.jpg"])
    post(c, f"/records/{again['id']}/delete?delete_files=1")
    assert len(stored(c)) == 2
    post(c, f"/records/{again['id']}/delete", 404)


def test_search(c):
    approve(c, tags=["travel"], ocr={"raw_text": "Issued in DHAKA"})
    approve(c, doc_type="bank_statement", variant="2025-01", reference_numbers={"account": "998877"})

    def hits(**q):
        return [d["doc_type"] for d in c.get("/records", query_string=q).get_json()["documents"]]

    assert hits(q="dhaka travel") == ["passport"]
    assert hits(q="998877") == ["bank_statement"]
    assert hits(q="Bank Statement 2025") == ["bank_statement"]
    assert hits(q="dhaka 998877") == []
    assert hits(type="passport") == ["passport"] and hits(person="father") == []
    assert len(hits()) == 2


def test_vocabulary(c):
    post(c, "/doc-types", action="add", key="rental_agreement", label="Rental", category="legal", multi_variant=True)
    post(c, "/doc-types", 409, action="add", key="rental_agreement", label="Rental", category="legal")
    post(c, "/doc-types", 400, action="add", key="../x", label="Bad", category="legal")
    post(c, "/doc-types", 400, action="remove", key="passport")
    doc = approve(c, doc_type="rental_agreement", variant="Flat 2")
    post(c, "/doc-types", action="remove", key="rental_agreement")
    assert post(c, f"/records/{doc['id']}/update", notes="still editable")["document"]["doc_type"] == "rental_agreement"
    post(c, "/custom-field", action="add", name="shelf", type="number")
    post(c, "/custom-field", 400, action="add", name="e", type="enum", options=[])
    assert approve(c, custom={"shelf": "abc"}, status=400) is None
    assert approve(c, custom={"priority": "urgent"}, status=400) is None
    doc = approve(c, custom={"shelf": "3", "priority": "high"})
    assert doc["custom"] == {"shelf": 3, "priority": "high"}
    post(c, "/custom-field", action="remove", name="shelf")
    assert post(c, f"/records/{doc['id']}/update", custom={"priority": "low"})["document"]["custom"] == \
        {"shelf": 3, "priority": "low"}
    post(c, "/persons", action="add", name="Rahim")
    approve(c, person="Rahim")
    post(c, "/persons", 409, action="remove", name="Rahim")


def test_dates(c):
    assert approve(c, issue_date="31/01/2025", status=400) is None
    assert approve(c, issue_date="2025-01-31", expiry_date="2024-01-01", status=400) is None


def test_profile_fill_and_ai_view(c):
    post(c, "/facts", person="self", facts=[
        {"key": "given_name", "label": "Given name", "value": "Ayesha"},
        {"key": "surname", "label": "Surname", "value": "Khan"},
        {"key": "tax_id_number", "label": "Tax ID", "value": "TIN555", "private": True},
        {"label": "Student Roll", "value": "R-77"}])
    approve(c, reference_numbers={"passport no": "A1234567"}, expiry_date="2030-01-01")
    approve(c, doc_type="language_test_score", scores={"IELTS": "7.5"})
    facts = {f["key"]: f for f in c.get("/api/fill?person=self").get_json()["facts"]}
    assert facts["full_name"]["value"] == "Ayesha Khan"
    assert facts["student_roll"]["value"] == "R-77"
    assert facts["passport_expiry_date"]["value"] == "2030-01-01"
    number = [f for f in facts.values() if f["value"] == "A1234567"]
    assert len(number) == 1 and number[0]["key"] == "passport_number" and number[0]["private"]
    text = c.get("/ai").get_data(as_text=True)
    assert "given_name: Ayesha" in text and "IELTS" not in text and "language_test_score_ielts: 7.5" in text
    assert "TIN555" not in text and "A1234567" not in text and "tax_id_number: [private]" in text
    assert "PASSPORT_SELF_ORIGINAL_UNDATED_exp-2030-01-01.pdf" in text
    narrow = c.get("/ai?q=surname,passport").get_data(as_text=True)
    assert "surname: Khan" in narrow and "passport |" in narrow and "Ayesha" not in narrow
    assert c.get("/ai?person=nobody").status_code == 404


def test_exports_and_restart(c):
    approve(c)
    data = json.loads(c.get("/export/json").data)
    assert data["documents"][0]["doc_type"] == "passport" and data["meta"]["schema_version"] == 3
    cabinet.init_storage()
    assert len(c.get("/records").get_json()["documents"]) == 1


def test_other_websites_are_locked_out(c):
    evil = {"Origin": "https://evil.example"}
    assert c.post("/discard", json={}, headers=evil).status_code == 403
    assert c.get("/records", headers=evil).status_code == 403
    assert c.get("/records", headers={"Host": "evil.example:5000"}).status_code == 403
    assert c.get("/records", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "image"}).status_code == 403
    assert c.post("/quit", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert c.get("/records", headers={"Origin": "chrome-extension://" + "a" * 32}).status_code == 403
    assert c.get("/records", headers={"Origin": cabinet.EXTENSION_ORIGIN}).status_code == 200


@pytest.mark.parametrize("name", ["..%5Ccabinet.db", "..%2Fcabinet.db", "_tmp%5Cx.pdf", "C:x.pdf", "nope.pdf"])
def test_storage_cannot_be_escaped(c, name):
    assert c.get(f"/storage/{name}").status_code == 404
