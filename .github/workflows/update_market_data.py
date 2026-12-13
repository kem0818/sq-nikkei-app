
import json
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

JST = timezone(timedelta(hours=9))

JPX_URL = (
    "https://www.jpx.co.jp/markets/derivatives/"
    "special-quotation/index.html"
)

JSON_FILE = Path("market-data.json")


def load_data():
    if JSON_FILE.exists():
        try:
            return json.loads(
                JSON_FILE.read_text(encoding="utf-8")
            )
        except (json.JSONDecodeError, OSError):
            print("既存JSONを読み込めません。")

    return {}


def get_jpx_sq():

    headers = {
        "User-Agent": "Mozilla/5.0"
    }

    response = requests.get(
        JPX_URL,
        headers=headers,
        timeout=30
    )

    response.raise_for_status()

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

        # 注記を除去
        label = re.sub(
            r"[（(]注\d+[）)]",
            "",
            cells[0]
        ).strip()

        # 日経225だけを対象にする
        # 日経225ミニオプションは除外
        if label != "日経225":
            continue

        # 日付取得
        date_match = re.search(
            r"(\d{4})/(\d{1,2})/(\d{1,2})",
            cells[1]
        )

        # SQ値取得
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

        value = float(
            value_match.group().replace(",", "")
        )

        month = int(date[5:7])

        # 3・6・9・12月はメジャーSQ
        # それ以外はミニSQ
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
        "JPXから日経225 SQ値を取得できませんでした"
    )


def main():

    data = load_data()

    now = datetime.now(JST).strftime(
        "%Y-%m-%d %H:%M"
    )

    sq = data.setdefault("sq", {})

    try:

        result = get_jpx_sq()

        # メジャー・ミニ別に保存
        sq[result["type"]] = {
            "value": result["value"],
            "date": result["date"]
        }

        # 最新SQ
        sq["latest"] = {
            "value": result["value"],
            "date": result["date"],
            "type": result["type"]
        }

        # 過去の取得履歴も保存
        history = sq.setdefault("history", {})

        history[result["date"]] = {
            "value": result["value"],
            "type": result["type"]
        }

        sq["status"] = "取得成功"
        sq["source"] = result["source"]

        sq.pop("error", None)

        print("SQ取得成功")
        print("日付:", result["date"])
        print("SQ値:", result["value"])
        print("種類:", result["type"])

    except Exception as error:

        sq["status"] = "取得失敗"
        sq["error"] = str(error)

        print("SQ取得エラー:", error)

    data["updatedAt"] = now

    JSON_FILE.write_text(
        json.dumps(
            data,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    print("JSON保存完了")


if __name__ == "__main__":
    main()

