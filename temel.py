import json
import os
import re
import unicodedata
from datetime import datetime

import pandas as pd
import requests

secret_value = os.getenv("TOKEN")
if not secret_value:
    raise ValueError("TOKEN ortam değişkeni bulunamadı.")

data = json.loads(secret_value)
TOKEN = data["TOKEN"]
CHAT_ID = data["CHAT_ID"]
CHAT_ID2 = data.get("CHAT_ID2")  # ikinci chat id

cache_file = "data/cache.csv"
stock_filter_file = "data/bist_tum.csv"
title_filter_file = "data/title.txt"
summary_filter_file = "data/summary.txt"

CODE_PATTERN = re.compile(r"\b([A-Z0-9]{3,6})\.pdf\b", re.IGNORECASE)


def normalize_text(s):
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s)
    s = s.lower()
    s = re.sub(r"\s+", "", s)
    return s


def is_pay_alim_satim(title):
    t = normalize_text(title)
    return "payalımsatım" in t or "payalimsatim" in t


def load_last_index():
    if os.path.exists(cache_file):
        df = pd.read_csv(cache_file)
        if "last_index" in df.columns and not df.empty:
            return int(df["last_index"].iloc[0])
    return 0


def save_last_index(value):
    os.makedirs(os.path.dirname(cache_file), exist_ok=True)
    df = pd.DataFrame({"last_index": [value]})
    df.to_csv(cache_file, index=False, encoding="utf-8")


def send_message(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload1 = {"chat_id": CHAT_ID, "text": text}
    requests.post(url, data=payload1, timeout=15)

    if CHAT_ID2:
        payload2 = {"chat_id": CHAT_ID2, "text": text}
        requests.post(url, data=payload2, timeout=15)


def load_stock_filters():
    if os.path.exists(stock_filter_file):
        return set(
            pd.read_csv(stock_filter_file, encoding="utf-8", usecols=[0])
            .iloc[:, 0]
            .dropna()
            .astype(str)
            .str.strip()
            .str.upper()
        )
    return set()


def load_title_filters():
    if os.path.exists(title_filter_file):
        with open(title_filter_file, "r", encoding="utf-8") as f:
            return {normalize_text(line) for line in f if line.strip()}
    return set()


def load_summary_filters():
    if os.path.exists(summary_filter_file):
        with open(summary_filter_file, "r", encoding="utf-8") as f:
            filters = []
            for line in f:
                if line.strip():
                    words = [normalize_text(w) for w in line.split(",") if w.strip()]
                    filters.append(words)
            return filters
    return []


def parse_stock_codes(raw_code):
    if raw_code is None or str(raw_code).strip() == "":
        return []
    return [c.strip().upper() for c in str(raw_code).split(",") if c.strip()]


def extract_code_from_attachments(item, basic):
    """Ek dosya adlarından (örn. ENDAE.pdf) şirket/hisse kodunu çıkarır."""
    candidates = []

    def collect_strings(obj):
        if isinstance(obj, str):
            candidates.append(obj)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                if any(
                    t in str(k).lower()
                    for t in ("file", "pdf", "attach", "doc", "name", "path", "url")
                ):
                    collect_strings(v)
                elif isinstance(v, (dict, list)):
                    collect_strings(v)
        elif isinstance(obj, list):
            for v in obj:
                collect_strings(v)

    for container in (basic, item):
        if isinstance(container, dict):
            for key in (
                "attachments",
                "attachmentList",
                "files",
                "documents",
                "fileList",
            ):
                if key in container:
                    collect_strings(container[key])
            for key in (
                "fileName",
                "pdfFileName",
                "attachmentName",
                "documentName",
            ):
                if key in container and container[key]:
                    candidates.append(str(container[key]))

    found = []
    for text in candidates:
        for match in CODE_PATTERN.findall(text):
            code = match.upper()
            if code not in found:
                found.append(code)
    return ", ".join(found) if found else None


def resolve_stock_code(item, basic):
    raw_code = basic.get("stockCode")
    if raw_code is not None and str(raw_code).strip() != "":
        return str(raw_code).strip()

    if is_pay_alim_satim(basic.get("title")):
        return extract_code_from_attachments(item, basic)

    return None


def filter_rows(rows):
    stock_filters = load_stock_filters()
    title_filters = load_title_filters()
    summary_filters = load_summary_filters()
    accepted = []

    for row in rows:
        codes = parse_stock_codes(row.get("stockCode"))
        if codes:
            if stock_filters:
                valid = [c for c in codes if c in stock_filters]
                if not valid:
                    continue
                row["stockCode"] = ", ".join(valid)
            else:
                row["stockCode"] = ", ".join(codes)
        else:
            row["stockCode"] = None

        title = normalize_text(row.get("title") or "")
        if title in title_filters:
            continue

        summary = normalize_text(row.get("summary") or "")
        blocked = False
        for group in summary_filters:
            if all(word in summary for word in group):
                blocked = True
                break
        if blocked:
            continue

        accepted.append(row)
    return accepted


def run():
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    url = "https://www.kap.org.tr/tr/api/disclosure/list/main"

    today = datetime.now().strftime("%d.%m.%Y")

    payload = {
        "fromDate": today,
        "toDate": today,
        "disclosureTypes": None,
        "fundTypes": None,
        "memberTypes": ["IGS"],
        "mkkMemberOid": None,
    }

    try:
        r = session.post(url, json=payload, timeout=30)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        send_message(f"API hatası: {e}")
        return

    last_index = load_last_index()
    rows = []
    if isinstance(data, list):
        for item in data:
            basic = item.get("disclosureBasic", {}) or {}
            disclosure_index = basic.get("disclosureIndex", 0)
            if disclosure_index > last_index:
                rows.append(
                    {
                        "stockCode": resolve_stock_code(item, basic),
                        "title": basic.get("title"),
                        "publishDate": basic.get("publishDate"),
                        "summary": basic.get("summary"),
                        "disclosureIndex": disclosure_index,
                    }
                )

    rows = filter_rows(rows)
    rows.sort(key=lambda x: x["disclosureIndex"])

    if rows:
        new_index = max(row["disclosureIndex"] for row in rows)
        save_last_index(new_index)
        now = datetime.now().strftime("%d %B %Y, %H:%M")
        for row in rows:
            link = f"https://www.kap.org.tr/tr/Bildirim/{row['disclosureIndex']}"
            msg = (
                f"{row['stockCode']} | {row['title']}\n"
                f"{row['publishDate']}\n"
                f"Özet: {row['summary']}\n"
                f"Link: {link}\n\n"
            )
            send_message(msg)
        send_message(f"Son index: {new_index}\nSon çalıştırma zamanı: {now}")
    else:
        send_message("Yeni bildirim yok.")


if __name__ == "__main__":
    run()
