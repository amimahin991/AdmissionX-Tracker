import os
import re
import io
import json
import hashlib
from datetime import datetime, timezone
from urllib.parse import urljoin

import requests
import pdfplumber

GEMINI_KEY = os.environ["GEMINI_API_KEY"]
MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
HEADERS = {"User-Agent": "Mozilla/5.0 (AdmissionX-Tracker)"}

# নিজের পছন্দের বিশ্ববিদ্যালয়ের সার্কুলার/নোটিশ পেজের URL এখানে দিন
SOURCES = [
    "https://admission.juniv.edu/",
    "https://admission.jnu.ac.bd/",
    "https://www.buet.ac.bd/",
    "https://acas.edu.bd/",
]

MAX_PDFS_PER_RUN = 5

DATA_FILE = "data.json"
PROCESSED_FILE = "processed.json"

PROMPT = """তুমি বাংলাদেশের বিশ্ববিদ্যালয় ভর্তি সার্কুলারের তথ্য বের করার সহকারী।
নিচের লেখা থেকে ভর্তি পরীক্ষা সম্পর্কিত প্রতিটি ইউনিট/রাউন্ডের তথ্য বের করো।
শুধু JSON array return করো, অন্য কিছু লিখো না। ভর্তি সম্পর্কিত না হলে [] return করো।
প্রতিটি object-এর fields:
- university (string)
- exam_name (string, যেমন "A ইউনিট")
- deadline (YYYY-MM-DD বা null, আবেদনের শেষ তারিখ)
- exam_date (YYYY-MM-DD বা null)
- application_status (string, যেমন "আবেদন চলছে")
তারিখ না পেলে অনুমান করো না, null দাও।

লেখা:
"""


def load_json(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def find_pdf_links(page_url):
    r = requests.get(page_url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    links = re.findall(r'href=["\']([^"\']+\.pdf)["\']', r.text, flags=re.I)
    return list(dict.fromkeys(urljoin(page_url, l) for l in links))


def extract_text(pdf_bytes):
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        text = "\n".join((p.extract_text() or "") for p in pdf.pages[:5])
    return text[:15000]


def ask_gemini(text):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
    body = {
        "contents": [{"parts": [{"text": PROMPT + text}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
    }
    r = requests.post(
        url,
        headers={"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"},
        json=body,
        timeout=120,
    )
    r.raise_for_status()
    raw = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw).strip()
    result = json.loads(raw)
    return result if isinstance(result, list) else []


def upsert(items, new_item):
    key = (new_item.get("university"), new_item.get("exam_name"))
    for i, old in enumerate(items):
        if (old.get("university"), old.get("exam_name")) == key:
            items[i] = new_item
            return
    items.append(new_item)


def main():
    data = load_json(DATA_FILE, {"updated_at": None, "items": []})
    processed = load_json(PROCESSED_FILE, [])
    done_this_run = 0

    for page in SOURCES:
        try:
            links = find_pdf_links(page)
        except Exception as e:
            print(f"[skip page] {page}: {e}")
            continue

        for link in links:
            if done_this_run >= MAX_PDFS_PER_RUN:
                break
            h = hashlib.sha256(link.encode()).hexdigest()
            if h in processed:
                continue
            try:
                pdf = requests.get(link, headers=HEADERS, timeout=60).content
                text = extract_text(pdf)
                if len(text.strip()) < 100:
                    print(f"[scanned/empty, skip] {link}")
                    processed.append(h)
                    continue

                items = ask_gemini(text)
                for it in items:
                    it["circular_url"] = link
                    upsert(data["items"], it)
                print(f"[ok] {link}: {len(items)} টি তথ্য")

                processed.append(h)
                done_this_run += 1
            except Exception as e:
                print(f"[error] {link}: {e}")

    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    save_json(DATA_FILE, data)
    save_json(PROCESSED_FILE, processed)


if __name__ == "__main__":
    main()
