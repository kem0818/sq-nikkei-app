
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

JST = timezone(timedelta(hours=9))

# =====================================
# JPX公式URL
# =====================================

SQ_URL = (
    "https://www.jpx.co.jp/markets/derivatives/"
    "special-quotation/index.html"
)

DAILY_URL = (
    "https://www.jpx.co.jp/markets/statistics-equities/"
    "program/"
)

WEEKLY_URL = (
    "https://www.jpx.co.jp/markets/statistics-equities/"
    "program/01-archives-00.html"
)

JSON_FILE = Path("market-data.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept-Language": "ja,en-US;q=0.9"
}

TIMEOUT = 40

NUMBER_PATTERN = r"[▲△+\-－]?\s*[\d,]+"


def now_jst():
    return datetime.now(JST).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def normalize(text):
    text = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"\s+", "", text)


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
        json.dumps(
            data,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )
    print("JSON保存完了:", JSON_FILE.resolve())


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

        year, month, day = map(
            int, date_match.groups()
        )

        date = f"{year:04d}-{month:02d}-{day:02d}"

        value = float(
            value_match.group().replace(",", "")
        )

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
# 2. 最新PDFをJPXページから探す
# =====================================

def get_latest_pdf_url(page_url, date_pattern):

    response = get_page(page_url)

    soup = BeautifulSoup(
        response.text,
        "html.parser"
    )

    candidates = []

    for row in soup.find_all("tr"):

        row_text = normalize(
            row.get_text(" ", strip=True)
        )

        date_match = re.search(
            date_pattern,
            row_text
        )

        if not date_match:
            continue

        for link in row.find_all("a", href=True):

            href = link["href"].strip()

            if ".pdf" not in href.lower():
                continue

            pdf_url = urljoin(page_url, href)

            candidates.append({
                "date": date_match.group(0),
                "url": pdf_url
            })

    if not candidates:
        raise ValueError(
            "JPXページから対象PDFを発見できません: "
            + page_url
        )

    result = candidates[0]

    print("対象PDF:", result["url"])
    print("対象日付:", result["date"])

    return result["url"]


# =====================================
# 3. PDFから文字と表を取得
# =====================================

def read_pdf(pdf_url):

    response = requests.get(
        pdf_url,
        headers=HEADERS,
        timeout=TIMEOUT
    )

    response.raise_for_status()

    tables = []
    full_text = []

    with pdfplumber.open(
        BytesIO(response.content)
    ) as pdf:

        for page in pdf.pages:

            full_text.append(
                page.extract_text() or ""
            )

            page_tables = page.extract_tables()

            if page_tables:
                tables.extend(page_tables)

    text = "\n".join(full_text)

    if not text.strip():
        raise ValueError("PDFの文字を抽出できません")

    return text, tables


# =====================================
# 4. 数字の変換
# =====================================

def parse_number(value):

    value = unicodedata.normalize(
        "NFKC",
        str(value or "")
    )

    value = value.replace(",", "")
    value = value.replace(" ", "")

    if not value:
        raise ValueError("空の数値です")

    negative = value.startswith(
        ("▲", "△", "-", "－")
    )

    value = re.sub(
        r"^[▲△+\-－]",
        "",
        value
    )

    number = int(value)

    return -number if negative else number


# =====================================
# 5. PDFの表から株数・金額を取得
# =====================================

def extract_position_row(tables, label):

    for table in tables:

        for row in table:

            if not row:
                continue

            first_cell = normalize(row[0])

            if first_cell != label:
                continue

            values = []

            for cell in row[1:]:

                if cell is None:
                    continue

                matches = re.findall(
                    NUMBER_PATTERN,
                    str(cell)
                )

                for match in matches:
                    values.append(parse_number(match))

            if len(values) == 6:

                result = {
                    "sell_current": values[0],
                    "sell_next": values[1],
                    "sell": values[2],
                    "buy_current": values[3],
                    "buy_next": values[4],
                    "buy": values[5]
                }

                print(label, "取得成功:", result)

                return result

    raise ValueError(
        label + "の表データを取得できません"
    )


# =====================================
# 6. 日付を取得
# =====================================

def extract_position_date(text):

    normalized = normalize(text)

    year_match = re.search(
        r"(\d{4})年",
        normalized
    )

    if not year_match:
        raise ValueError("PDFの年を取得できません")

    year = int(year_match.group(1))

    date_match = re.search(
        r"現物ポジション（(\d{1,2})月(\d{1,2})日現在）",
        normalized
    )

    if not date_match:
        date_match = re.search(
            r"現物ポジション\((\d{1,2})月(\d{1,2})日現在\)",
            normalized
        )

    if not date_match:
        raise ValueError("裁定残高の基準日を取得できません")

    month, day = map(
        int, date_match.groups()
    )

    return f"{year:04d}-{month:02d}-{day:02d}"


# =====================================
# 7. 日別裁定残高：株数
# =====================================

def get_daily_arbitrage():

    pdf_url = get_latest_pdf_url(
        DAILY_URL,
        r"\d{4}年\d{1,2}月\d{1,2}日売買分"
    )

    text, tables = read_pdf(pdf_url)

    date = extract_position_date(text)

    shares = extract_position_row(
        tables,
        "株数"
    )

    return {
        "date": date,
        "unit": "千株",
        "buy": shares["buy"],
        "sell": shares["sell"],
        "buy_current": shares["buy_current"],
        "buy_next": shares["buy_next"],
        "sell_current": shares["sell_current"],
        "sell_next": shares["sell_next"],
        "source": pdf_url
    }


# =====================================
# 8. 週間裁定残高：株数・金額
# =====================================

def get_weekly_arbitrage():

    pdf_url = get_latest_pdf_url(
        WEEKLY_URL,
        r"\d{4}年\d{1,2}月\d{1,2}日～\d{1,2}月\d{1,2}日"
    )

    text, tables = read_pdf(pdf_url)

    date = extract_position_date(text)

    shares = extract_position_row(
        tables,
        "株数"
    )

    amounts = extract_position_row(
        tables,
        "金額"
    )

    return {
        "date": date,
        "share_unit": "千株",
        "amount_unit": "百万円",
        "buy_shares": shares["buy"],
        "sell_shares": shares["sell"],
        "buy_amount": amounts["buy"],
        "sell_amount": amounts["sell"],
        "source": pdf_url
    }


# =====================================
# 9. 裁定残高の更新
# =====================================

def update_arbitrage(data):

    arbitrage = data.setdefault(
        "arbitrage",
        {}
    )

    # 日別株数
    try:

        daily = get_daily_arbitrage()

        arbitrage["daily"] = {
            **daily,
            "status": "取得成功",
            "updatedAt": now_jst()
        }

        arbitrage["status_daily"] = "取得成功"
        arbitrage.pop("error_daily", None)

        print("日別裁定残高取得成功")

    except Exception as error:

        arbitrage["status_daily"] = "取得失敗"
        arbitrage["error_daily"] = str(error)

        print("日別裁定残高取得失敗:", repr(error))

    # 週間株数・金額
    try:

        weekly = get_weekly_arbitrage()

        arbitrage["weekly"] = {
            **weekly,
            "status": "取得成功",
            "updatedAt": now_jst()
        }

        arbitrage["status_weekly"] = "取得成功"
        arbitrage.pop("error_weekly", None)

        print("週間裁定残高取得成功")

    except Exception as error:

        arbitrage["status_weekly"] = "取得失敗"
        arbitrage["error_weekly"] = str(error)

        print("週間裁定残高取得失敗:", repr(error))


# =====================================
# 10. メイン処理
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
