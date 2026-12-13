Python

import json
import re
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

JST = timezone(timedelta(hours=9))
JPX_URL = "https://www.jpx.co.jp/markets/derivatives/special-quotation/index.html"
JSON_FILE = Path("market-data.json")


def load_data():
    if JSON_FILE.exists():
        try:
            return json.loads(JSON_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def get_jpx_sq():
    response = requests.get(
        JPX_URL,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=30
    )
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    for row in soup.find_all("tr"):
        cells = [
            cell.get_text(" ", strip=True)
            for cell in row.find_all(["td", "th"])
        ]

        if len(cells) < 3:
            continue

        if cells[0].strip() != "日経225":
            continue

        date_match = re.search(
            r"(\d{4})/(\d{1,2})/(\d{1,2})",
            cells[1]
        )

        value_match = re.search(
            r"[\d,]+\.\d+",
            cells[2]
        )

        if not date_match or not value_match:
            continue

        date = (
            f"{int(date_match.group(1)):04d}-"
            f"{int(date_match.group(2)):02d}-"
            f"{int(date_match.group(3)):02d}"
        )

        value = float(value_match.group().replace(",", ""))

        month = int(date[5:7])

        kind = (
            "major"
            if month in (3, 6, 9, 12)
            else "mini"
        )

        return {
            "value": value,
            "date": date,
            "type": kind,
            "source": "JPX"
        }

    raise ValueError("JPXページから日経225 SQ値を確認できません")


def main():
    data = load_data()

    now = datetime.now(JST).strftime("%Y-%m-%d %H:%M")

    sq = data.setdefault("sq", {})
    old = sq.get("latest", {})

    try:
        result = get_jpx_sq()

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

        print("SQ取得成功:", result)

    except Exception as error:
        sq["status"] = "取得失敗"
        sq["error"] = str(error)
        print("SQ取得エラー:", error)

    data["updatedAt"] = now

    JSON_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    print("JSON保存完了")


if __name__ == "__main__":
    main()
