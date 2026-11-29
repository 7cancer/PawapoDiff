"""Bounded CSV/XLSX glossary import and deterministic bilingual matching."""

import csv
from io import BytesIO, StringIO
import re
import unicodedata
from zipfile import ZipFile, BadZipFile
from openpyxl import load_workbook

HEADERS = {
    "日本語表記": "source",
    "日本語": "source",
    "source": "source",
    "正式な英語表記": "target",
    "正式英語表記": "target",
    "英語表記": "target",
    "target": "target",
    "許容する別表記": "aliases",
    "許容表記": "aliases",
    "aliases": "aliases",
}


def normalize(text, options):
    value = unicodedata.normalize("NFC", text)
    if not options.get("case_sensitive", True):
        value = value.casefold()
    if not options.get("space_sensitive", True):
        value = re.sub(r"\s+", "", value)
    if not options.get("punctuation_sensitive", True):
        value = "".join(c for c in value if not unicodedata.category(c).startswith("P"))
    return value


def contains(text, term, options):
    text, term = normalize(text, options), normalize(term, options)
    if not term:
        return False
    # Do not accept "Alpha" inside "Alphabet" as an official English name.
    left = r"(?<![A-Za-z0-9_])" if term[0].isascii() and term[0].isalnum() else ""
    right = r"(?![A-Za-z0-9_])" if term[-1].isascii() and term[-1].isalnum() else ""
    return bool(re.search(left + re.escape(term) + right, text))


def parse_table(content, filename, options=None):
    if len(content) > 5 * 1024 * 1024:
        raise ValueError("対応表は5MB以下にしてください。")
    options = options or {}
    if filename.lower().endswith(".xlsx"):
        try:
            with ZipFile(BytesIO(content)) as archive:
                if (
                    len(archive.infolist()) > 2000
                    or sum(i.file_size for i in archive.infolist()) > 30 * 1024 * 1024
                ):
                    raise ValueError("展開後の対応表が大きすぎます。")
            book = load_workbook(BytesIO(content), read_only=True, data_only=False)
            try:
                rows = []
                for row in book.active.iter_rows(max_row=5002, max_col=10):
                    if any(c.data_type == "f" for c in row):
                        raise ValueError("対応表に数式を含めないでください。")
                    rows.append([str(c.value or "").strip() for c in row])
            finally:
                book.close()
        except (BadZipFile, KeyError, OSError) as error:
            raise ValueError("Excel対応表を読み込めません。") from error
    elif filename.lower().endswith(".csv"):
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = content.decode("cp932")
            except UnicodeDecodeError as error:
                raise ValueError("CSVはUTF-8またはCP932で保存してください。") from error
        rows = list(csv.reader(StringIO(text)))
    else:
        raise ValueError("対応表はCSVまたは.xlsxを指定してください。")
    if not rows:
        raise ValueError("対応表が空です。")
    headers = [HEADERS.get(str(c).strip(), "") for c in rows[0]]
    if (
        headers.count("source") != 1
        or headers.count("target") != 1
        or headers.count("aliases") > 1
    ):
        raise ValueError("日本語表記・正式な英語表記の列を各1つ用意してください。")
    result, errors, seen = [], [], {}
    if len(rows) > 5001:
        raise ValueError("対応表は5000行以下にしてください。")
    for number, values in enumerate(rows[1:], 2):
        if not any(values):
            continue
        data = {
            h: str(values[i]).strip()
            for i, h in enumerate(headers)
            if h and i < len(values)
        }
        source, target = data.get("source", ""), data.get("target", "")
        aliases = [
            s.strip() for s in re.split(r"[|\n]", data.get("aliases", "")) if s.strip()
        ]
        if not source or not target or max(map(len, [source, target, *aliases])) > 2000:
            errors.append(
                {"row": number, "message": "日本語・英語の必須値または長さが不正です。"}
            )
            continue
        identity = normalize(source, options)
        if not identity or not normalize(target, options):
            errors.append(
                {"row": number, "message": "照合条件で正規化すると空文字になります。"}
            )
            continue
        signature = sorted({normalize(t, options) for t in [target, *aliases]})
        if identity in seen:
            errors.append(
                {
                    "row": number,
                    "message": "同じ日本語の重複・矛盾です。先行行: "
                    + str(seen[identity][0]),
                }
            )
        else:
            seen[identity] = (number, signature)
        result.append(
            {"row": number, "source": source, "target": target, "aliases": aliases}
        )
    return {
        "entries": result,
        "errors": errors,
        "options": options,
        "filename": filename,
    }
