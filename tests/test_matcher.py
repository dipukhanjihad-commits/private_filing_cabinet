"""Checks the extension's field matching with the app's real data. Needs Node.js."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_app import approve, c, post  # noqa: F401

MATCHER = Path(__file__).resolve().parent.parent / "extension" / "matcher.js"
PROFILE = {
    "full_name": "Ayesha Khan", "given_name": "Ayesha", "surname": "Khan", "date_of_birth": "1999-03-07",
    "gender": "Female", "nationality": "Bangladeshi", "father_name": "Karim Khan", "mother_name": "Salma Khan",
    "email": "a@example.com", "phone": "+8801700000000", "address_line1": "12 Lake Road", "city": "Dhaka",
    "postal_code": "1205", "country": "Bangladesh", "national_id_number": "1234567890", "institution": "BUET",
    "gpa": "3.85", "graduation_year": "2021", "permanent_address": "Village X", "bank_account_number": "555666"}

# (label, section heading, name attribute) -> expected detail, or None when nothing may be filled
CASES = [
    ("Full Name *", "", "", "full_name"), ("Name", "Admission Application", "", "full_name"),
    ("Name", "University Application Form", "", "full_name"), ("Applicant's Name", "", "", "full_name"),
    ("Full name (as in passport)", "Passport information", "", "full_name"),
    ("First Name", "", "", "given_name"), ("Given name(s)", "", "", "given_name"), ("", "", "firstName", "given_name"),
    ("Last Name", "", "", "surname"), ("Family name", "", "", "surname"), ("", "", "lname", "surname"),
    ("Father's Name", "", "", "father_name"), ("Name", "Father's details", "", "father_name"),
    ("Mother’s full name", "", "", "mother_name"),
    ("Email", "Father's details", "", None), ("Name", "Emergency contact", "", None), ("Name", "Bank details", "", None),
    ("Guardian name", "", "", None), ("Username", "", "", None), ("Company name", "", "", None),
    ("Referee email", "", "", None), ("Middle name", "", "", None), ("Nickname", "", "", None),
    ("Email address", "", "", "email"), ("E-mail", "", "", "email"), ("Confirm email", "", "", "email"),
    ("Email ID", "", "", "email"),
    ("Mobile No.", "", "", "phone"), ("Phone number", "", "", "phone"), ("Contact number", "", "", "phone"),
    ("Country code", "", "", None), ("Roll number", "", "", None), ("Father's phone", "", "", None),
    ("Date of Birth", "", "", "date_of_birth"), ("DOB", "", "", "date_of_birth"), ("Birth date", "", "", "date_of_birth"),
    ("Date", "", "", None), ("Date of issue", "", "", None), ("Place of birth", "", "", None),
    ("Sex", "", "", "gender"), ("Nationality", "", "", "nationality"),
    ("Address", "", "", "full_address"), ("Present address", "", "", "full_address"),
    ("Permanent Address", "", "", "permanent_address"), ("Address line 1", "", "", "address_line1"),
    ("Street address", "", "", "address_line1"), ("City", "", "", "city"), ("ZIP / Postal code", "", "", "postal_code"),
    ("Country", "", "", "country"), ("Country of birth", "", "", None),
    ("Passport No", "", "", "passport_number"), ("Number", "Passport details", "", "passport_number"),
    ("Passport expiry date", "", "", "passport_expiry_date"), ("Date of expiry", "Passport", "", "passport_expiry_date"),
    ("Expiry of passport", "", "", "passport_expiry_date"), ("Place of issue", "Passport", "", None),
    ("NID Number", "", "", "national_id_number"), ("National ID", "", "", "national_id_number"),
    ("Visa number", "", "", None), ("Bank account number", "", "", "bank_account_number"),
    ("University", "", "", "institution"), ("Name of institution", "", "", "institution"),
    ("CGPA", "Education", "", "gpa"), ("Year of graduation", "", "", "graduation_year"), ("IELTS score", "", "", None),
    ("Comments", "", "", None), ("How did you hear about us?", "", "", None), ("Amount", "", "", None),
]
OPTIONS = {
    "gender": [["", "Select"], ["1", "Male"], ["2", "Female"]],
    "country": [["", "Select"], ["BE", "Belgium"], ["BD", "Bangladesh"]],
}
FORMATS = [  # field, detail key, date part, expected value (None = refuses to fill)
    ({"type": "text", "placeholder": "DD/MM/YYYY"}, "date_of_birth", None, "07/03/1999"),
    ({"type": "text", "placeholder": "mm-dd-yy"}, "date_of_birth", None, "03-07-99"),
    ({"type": "date"}, "date_of_birth", None, "1999-03-07"),
    ({"type": "text"}, "date_of_birth", "year", "1999"),
    ({"type": "select", "options": [["3", "March"], ["4", "April"]]}, "date_of_birth", "month", "3"),
    ({"type": "select", "options": [["x7", "7"], ["x8", "8"]]}, "date_of_birth", "day", "x7"),
    ({"type": "select", "options": OPTIONS["gender"]}, "gender", None, "2"),
    ({"type": "radio", "options": [["M", "M"], ["F", "F"]]}, "gender", None, "F"),
    ({"type": "select", "options": OPTIONS["country"]}, "country", None, "BD"),
    ({"type": "select", "options": [["bd", "BD"], ["in", "IN"]]}, "country", None, "bd"),
    ({"type": "select", "options": [["1", "India"]]}, "country", None, None),
    ({"type": "text", "maxLength": 5}, "full_name", None, None),
    ({"type": "number"}, "phone", None, None),
    ({"type": "number"}, "gpa", None, "3.85"),
]
SCRIPT = """
const M = require(process.argv[1]);
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const blank = { label: '', section: '', name: '', htmlId: '', placeholder: '', autocomplete: '', type: 'text' };
console.log(JSON.stringify({
  matches: input.fields.map(f => M.bestFact({ ...blank, ...f }, input.facts)?.fact.key ?? null),
  parts: input.parts.map(f => { const b = M.bestFact({ ...blank, ...f }, input.facts); return [b?.fact.key ?? null, b?.part ?? null]; }),
  values: input.formats.map(([f, key, part]) => M.format({ ...blank, ...f,
    options: f.options?.map(([value, text]) => ({ value, text })) }, input.facts.find(x => x.key === key), part).value ?? null),
  docs: input.files.map(f => { const d = M.bestDocument({ ...blank, ...f }, input.documents); return d?.doc_type ?? null; }),
  picks: ['', '.pdf', 'image/*', '.jpg,.png', '.docx'].map(a => M.pickFile(a, input.documents[0])?.type ?? null),
}));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_matching(c):  # noqa: F811
    post(c, "/facts", person="self", facts=[{"key": k, "value": v} for k, v in PROFILE.items()])
    approve(c, reference_numbers={"number": "A1234567"}, issue_date="2020-01-01", expiry_date="2030-01-01")
    approve(c, doc_type="resume_cv")
    approve(c, doc_type="national_id")
    data = c.get("/api/fill").get_json()
    files = [("Upload passport copy", "passport"), ("CV", "resume_cv"), ("Resume", "resume_cv"),
             ("NID scan", "national_id"), ("Transcript", None), ("Attachment", None)]
    parts = [({"label": "Day", "section": "Date of birth"}, ["date_of_birth", "day"]),
             ({"label": "Birth Year"}, ["date_of_birth", "year"]),
             ({"label": "Month", "section": "Passport expiry date"}, ["passport_expiry_date", "month"]),
             ({"autocomplete": "bday-month"}, ["date_of_birth", "month"]), ({"label": "Year"}, [None, None])]
    sent = {"facts": data["facts"], "documents": data["documents"],
            "fields": [{"label": label, "section": section, "name": name} for label, section, name, _ in CASES],
            "parts": [p[0] for p in parts], "formats": [f[:3] for f in FORMATS],
            "files": [{"label": f[0], "type": "file"} for f in files]}
    out = subprocess.run(["node", "-e", SCRIPT, str(MATCHER)], input=json.dumps(sent), capture_output=True,
                         text=True, encoding="utf-8", check=True)
    got = json.loads(out.stdout)
    wrong = [(case, found) for case, found in zip(CASES, got["matches"]) if case[3] != found]
    assert not wrong
    assert got["parts"] == [p[1] for p in parts]
    assert got["values"] == [f[3] for f in FORMATS]
    assert got["docs"] == [f[1] for f in files]
    assert got["picks"] == ["application/pdf", "application/pdf", "image/jpeg", "image/jpeg", None]
