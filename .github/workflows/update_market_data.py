
import json
import re
import unicodedata
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

JST = timezone(timedelta(hours=9))

JPX_URL = "https://www.jpx.co.jp/markets/derivatives/special-quotation/"

# GitHub Actionsのルートフォルダに保存
JSON_FILE = Path("market-data.json")


def load_data():
    if JSON_FILE.exists():
        try:
            return json.loads(
                JSON_FILE.read_text(encoding="utf-8")
            )
        except Exception as error:
            print("JSON読み込みエラー:", error)

    return {}


def normalize_text(text):
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"\s+", "", text)


def get_jpx_sq():

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept-Language": "ja,en-US;q=0.9"
    }

    response = requests.get(
        JPX_URL,
        headers=headers,
        timeout=30
    )

    response.raise_for_status()
    response.encoding = response.apparent_encoding

    soup = BeautifulSoup(
        response.text,
        "html.parser"
    )

    for row in soup.find_all("tr"):

        cells = [
            cell.get_text(" ", strip=True)
            for cell in row.find_all(["td", "th"])
        ]

        if len(cells) < 3:
            continue

        label = normalize_text(cells[0])

        # 日経225の行だけを取得
        # 注記番号などを除去して判定
        label = re.sub(r"[（(]注\d+[）)]", "", label)

        if label != "日経225":
            continue

        # 日付
        date_match = re.search(
            r"(\d{4})/(\d{1,2})/(\d{1,2})",
            unicodedata.normalize("NFKC", cells[1])
        )

        # SQ値
        value_match = re.search(
            r"[\d,]+\.\d+",
            unicodedata.normalize("NFKC", cells[2])
        )

        if not date_match or not value_match:
            continue

        year = int(date_match.group(1))
        month = int(date_match.group(2))
        day = int(date_match.group(3))

        date = (
            f"{year:04d}-{month:02d}-{day:02d}"
        )

        value = float(
            value_match.group().replace(",", "")
        )

        # 3・6・9・12月はメジャーSQ
        # その他の月はマイナーSQ
        sq_type = (
            "major"
            if month in (3, 6, 9, 12)
            else "mini"
        )

        return {
            "value": value,
            "date": date,
            "type": sq_type,
            "source": "JPX"
        }

    raise ValueError(
        "JPXの日経225の行を読み取れませんでした。"
        "ページのHTML構造を確認してください。"
    )


def main():

    data = load_data()

    now = datetime.now(JST).strftime(
        "%Y-%m-%d %H:%M:%S"
    )

    sq = data.setdefault("sq", {})

    try:

        result = get_jpx_sq()

        history = sq.setdefault("history", {})

        history[result["date"]] = {
            "value": result["value"],
            "type": result["type"],
            "source": result["source"]
        }

        sq[result["type"]] = {
            "value": result["value"],
            "date": result["date"]
        }

        sq["latest"] = {
            "value": result["value"],
            "date": result["date"],
            "type": result["type"]
        }

        sq["status"] = "取得成功"
        sq["source"] = result["source"]
        sq["updatedAt"] = now

        sq.pop("error", None)

        print("SQ取得成功")
        print("日付:", result["date"])
        print("SQ値:", result["value"])
        print("種類:", result["type"])

    except Exception as error:

        sq["status"] = "取得失敗"
        sq["error"] = str(error)

        print("SQ取得失敗:", repr(error))

    data["updatedAt"] = now

    JSON_FILE.write_text(
        json.dumps(
            data,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    print("JSON保存完了:", JSON_FILE.resolve())


if __name__ == "__main__":
    main()
