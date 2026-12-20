# Private Filing Cabinet

Turns messy scans into named, searchable records on your own computer, and fills web forms from them.
It has no accounts and no cloud, and it makes no outside connections.

## Set up

You need Python 3.10 or newer and Tesseract OCR. Run these in this folder.

**Windows**

1. `winget install --id UB-Mannheim.TesseractOCR -e`
2. `python -m venv .venv`
3. `.venv\Scripts\python -m pip install -r requirements.txt`
4. Double-click `start.vbs`. Your browser opens http://127.0.0.1:5000.

**macOS:** `brew install tesseract tesseract-lang`, `pip install -r requirements.txt`, `python app.py`

**Linux:** `sudo apt install tesseract-ocr tesseract-ocr-ben`, `pip install -r requirements.txt`, `python app.py`

On Windows, languages other than English need a data file. Download `<lang>.traineddata` from
https://github.com/tesseract-ocr/tessdata_fast into a `tessdata` folder here. For "Bangla + English",
put both `ben.traineddata` and `eng.traineddata` there.

Use **Quit** in the app to stop it. If it fails to start, look in `cabinet.log`.

## Fill forms with the extension

1. Open `chrome://extensions` (or `edge://extensions`) and turn on **Developer mode**.
2. Click **Load unpacked** and choose the `extension` folder.
3. Enter your details on the app's **Profile** tab. Numbers on saved documents are added automatically.
4. Open a form, then click the extension or press Alt+Shift+F. Check the list and press **Fill**.

It can also attach your saved files to upload fields. It never submits a form, and it skips passwords,
card numbers and one-time codes. The app must be running.

## Fill forms with Claude

Ask Claude: *"Read http://127.0.0.1:5000/ai, then fill this form."* That page is a short text list of your
details and files. Add `?person=father` for someone else, or `?q=email,phone` for only some lines.
Values marked Private show as `[private]`, so fill those yourself with the extension.

## Your data

Everything is in `cabinet.db` and `storage/`. Copy both to move or back up the app, or use **Export ZIP**
and unzip it here. The files are not encrypted, so anyone who can open this folder can read them.
Git ignores them; keep it that way, because they hold your identity documents.

Run the tests with `pip install pytest` and `python -m pytest tests`.
