
import json
import re
import unicodedata
from io import BytesIO
from pathlib import Path
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin

import requests
import pdfplumber
from bs4 import BeautifulSoup

# =====================================
# 基本設定
# =====================================

JST = timezone(timedelta(hours=9))

SQ_URL = (
    "https://www.jpx.co.jp/markets/derivatives/"
    "special-quotation/index.html"
)

DAILY_URL = (
    "https://www.jpx.co.jp/markets/statistics-equities/"
    "program/"
)

JSON_FILE = Path("market-data.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept-Language": "ja,en-US;q=0.9"
}

TIMEOUT = 40


def now_jst():
    return datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S")


def normalize(value):
    value = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", "", value)


def load_data():
    if JSON_FILE.exists():
        try:
            return json.loads(
                JSON_FILE.read_text(encoding="utf-8")
            )
        except Exception as error:
            print("JSON読み込みエラー:", error)

    return {}


def save_data(data):
    JSON_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )
    print("JSON保存完了")


def get_page(url):
    response = requests.get(
        url,
        headers=HEADERS,
        timeout=TIMEOUT
    )
    response.raise_for_status()
    response.encoding = response.apparent_encoding
    return response


# =====================================
# 1. SQ値取得
# =====================================

def get_jpx_sq():

    response = get_page(SQ_URL)
    soup = BeautifulSoup(response.text, "html.parser")

    for row in soup.find_all("tr"):

        cells = [
            cell.get_text(" ", strip=True)
            for cell in row.find_all(["td", "th"])
        ]

        if len(cells) < 3:
            continue

        label = normalize(cells[0])
        label = re.sub(r"[（(]注\d+[）)]", "", label)

        if label != "日経225":
            continue

        date_match = re.search(
            r"(\d{4})/(\d{1,2})/(\d{1,2})",
            unicodedata.normalize("NFKC", cells[1])
        )

        value_match = re.search(
            r"[\d,]+\.\d+",
            unicodedata.normalize("NFKC", cells[2])
        )

        if not date_match or not value_match:
            continue

        year, month, day = map(int, date_match.groups())

        return {
            "value": float(value_match.group().replace(",", "")),
            "date": f"{year:04d}-{month:02d}-{day:02d}",
            "type": "major" if month in (3, 6, 9, 12) else "mini",
            "source": "JPX"
        }

    raise ValueError("SQ値を読み取れません")


def update_sq(data):

    sq = data.setdefault("sq", {})

    try:
        result = get_jpx_sq()

        history = sq.setdefault("history", {})

        history[result["date"]] = {
            "value": result["value"],
            "type": result["type"],
            "source": "JPX"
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
        sq["source"] = "JPX"
        sq["updatedAt"] = now_jst()
        sq.pop("error", None)

        print("SQ取得成功:", result)

    except Exception as error:
        sq["status"] = "取得失敗"
        sq["error"] = str(error)
        print("SQ取得失敗:", repr(error))


# =====================================
# 2. JPX日次PDFを探す
# =====================================

def get_latest_daily_pdf():

    response = get_page(DAILY_URL)
    soup = BeautifulSoup(response.text, "html.parser")

    candidates = []

    for link in soup.find_all("a", href=True):

        href = link["href"].strip()

        if ".pdf" not in href.lower():
            continue

        # リンクの親要素から日付を探す
        parent = link

        for _ in range(6):

            if parent is None:
                break

            text = normalize(
                parent.get_text(" ", strip=True)
            )

            match = re.search(
                r"(20\d{2})年(\d{1,2})月(\d{1,2})日売買分",
                text
            )

            if match:
                year, month, day = map(int, match.groups())

                candidates.append({
                    "date": f"{year:04d}-{month:02d}-{day:02d}",
                    "url": urljoin(DAILY_URL, href)
                })
                break

            parent = parent.parent

    if not candidates:
        raise ValueError(
            "JPX日次ページからPDFを取得できません"
        )

    candidates.sort(
        key=lambda item: item["date"],
        reverse=True
    )

    result = candidates[0]

    print("日次PDF:", result["url"])
    print("対象日:", result["date"])

    return result


# =====================================
# 3. PDF文字を読み取る
# =====================================

def read_pdf(pdf_url):

    response = requests.get(
        pdf_url,
        headers=HEADERS,
        timeout=TIMEOUT
    )

    response.raise_for_status()

    pages_text = []

    with pdfplumber.open(BytesIO(response.content)) as pdf:

        for page in pdf.pages:
            pages_text.append(page.extract_text() or "")

    text = "\n".join(pages_text)

    if not text.strip():
        raise ValueError("PDFの文字を読み取れません")

    return text


# =====================================
# 4. 日付を読み取る
# =====================================

def extract_position_date(text):

    normalized = normalize(text)

    match = re.search(
        r"現物ポジション[（(](\d{1,2})月(\d{1,2})日現在[）)]",
        normalized
    )

    if not match:
        raise ValueError("現物ポジションの日付を取得できません")

    month, day = map(int, match.groups())

    year_match = re.search(r"(20\d{2})年", normalized)

    if not year_match:
        raise ValueError("PDFの年を取得できません")

    year = int(year_match.group(1))

    return f"{year:04d}-{month:02d}-{day:02d}"


# =====================================
# 5. 裁定株数を読み取る
# =====================================

def extract_arbitrage_shares(text):

    normalized = normalize(text)

    # 現物ポジションの部分だけを対象にする
    parts = re.split(
        r"現物ポジション",
        normalized,
        maxsplit=1
    )

    if len(parts) < 2:
        raise ValueError("現物ポジションの欄がありません")

    position_text = parts[1]

    # 株数の行にある6つの数字を取得
    match = re.search(
        r"株数([▲△+\-－]?\d[\d,]*)"
        r"([▲△+\-－]?\d[\d,]*)"
        r"([▲△+\-－]?\d[\d,]*)"
        r"([▲△+\-－]?\d[\d,]*)"
        r"([▲△+\-－]?\d[\d,]*)"
        r"([▲△+\-－]?\d[\d,]*)",
        position_text
    )

    if not match:
        raise ValueError("株数の6項目を読み取れません")

    values = []

    for item in match.groups():

        item = item.replace(",", "")

        negative = item.startswith(("▲", "△", "-", "－"))

        item = re.sub(r"^[▲△+\-－]", "", item)

        number = int(item)

        values.append(-number if negative else number)

    return {
        "sell_current": values[0],
        "sell_next": values[1],
        "sell": values[2],
        "buy_current": values[3],
        "buy_next": values[4],
        "buy": values[5]
    }


# =====================================
# 6. 日次裁定残高取得
# =====================================

def get_daily_arbitrage():

    pdf = get_latest_daily_pdf()

    text = read_pdf(pdf["url"])

    date = extract_position_date(text)

    shares = extract_arbitrage_shares(text)

    return {
        "date": date,
        "unit": "千株",
        "buy": shares["buy"],
        "sell": shares["sell"],
        "buy_current": shares["buy_current"],
        "buy_next": shares["buy_next"],
        "sell_current": shares["sell_current"],
        "sell_next": shares["sell_next"],
        "source": pdf["url"]
    }


# =====================================
# 7. 裁定残高更新
# =====================================

def update_arbitrage(data):

    arbitrage = data.setdefault("arbitrage", {})

    try:

        daily = get_daily_arbitrage()

        arbitrage["daily"] = {
            **daily,
            "status": "取得成功",
            "updatedAt": now_jst()
        }

        arbitrage["status_daily"] = "取得成功"
        arbitrage.pop("error_daily", None)

        print("日次裁定残高取得成功:", daily)

    except Exception as error:

        arbitrage["status_daily"] = "取得失敗"
        arbitrage["error_daily"] = str(error)

        print("日次裁定残高取得失敗:", repr(error))

    # 週次プログラム売買は裁定残高とは別統計
    arbitrage["status_weekly"] = "別統計・未取得"
    arbitrage["weekly_note"] = (
        "週次プログラム売買金額は日次裁定残高とは別の統計です。"
    )


# =====================================
# 8. メイン処理
# =====================================

def main():

    print("===== 市場データ更新開始 =====")

    data = load_data()

    update_sq(data)

    update_arbitrage(data)

    data["updatedAt"] = now_jst()

    save_data(data)

    print("===== 市場データ更新終了 =====")


if __name__ == "__main__":
    main()
