
import json
import re
import unicodedata
from datetime import datetime, timezone, timedelta
from pathlib import Path
from io import BytesIO

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

JST = timezone(timedelta(hours=9))

# JPX公式ページ
SQ_URL = (
    "https://www.jpx.co.jp/markets/derivatives/"
    "special-quotation/index.html"
)

ARBITRAGE_DAILY_URL = (
    "https://www.jpx.co.jp/markets/statistics-equities/"
    "program/"
)

ARBITRAGE_WEEKLY_URL = (
    "https://www.jpx.co.jp/markets/statistics-equities/"
    "program/01.html"
)

# JSONはGitHub Actionsの実行ルートに保存
JSON_FILE = Path("market-data.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept-Language": "ja,en-US;q=0.9"
}

TIMEOUT = 40


def now_jst():
    return datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S")


def normalize_text(text):
    text = unicodedata.normalize("NFKC", text)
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


# =====================================
# 1. SQ値取得
# =====================================

def get_jpx_sq():

    response = requests.get(
        SQ_URL,
        headers=HEADERS,
        timeout=TIMEOUT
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

    raise ValueError("日経225のSQ値が見つかりません")


def update_sq(data):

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
        sq["source"] = "JPX"
        sq["updatedAt"] = now_jst()
        sq.pop("error", None)

        print("SQ取得成功:", result)

    except Exception as error:
        sq["status"] = "取得失敗"
        sq["error"] = str(error)
        print("SQ取得失敗:", repr(error))


# =====================================
# 2. JPX PDF取得
# =====================================

def get_latest_pdf_url(page_url):

    response = requests.get(
        page_url,
        headers=HEADERS,
        timeout=TIMEOUT
    )

    response.raise_for_status()
    response.encoding = response.apparent_encoding

    soup = BeautifulSoup(
        response.text,
        "html.parser"
    )

    # ページ上部に掲載された最新PDFを探す
    for link in soup.find_all("a", href=True):

        href = link["href"].strip()

        if ".pdf" not in href.lower():
            continue

        from urllib.parse import urljoin

        pdf_url = urljoin(page_url, href)

        print("JPX PDF発見:", pdf_url)

        return pdf_url

    raise ValueError(
        "JPXページからPDFが見つかりません: "
        + page_url
    )


def download_pdf_text(pdf_url):

    response = requests.get(
        pdf_url,
        headers=HEADERS,
        timeout=TIMEOUT
    )

    response.raise_for_status()

    reader = PdfReader(BytesIO(response.content))

    pages = []

    for page in reader.pages:
        pages.append(page.extract_text() or "")

    text = "\n".join(pages)

    if not text.strip():
        raise ValueError("PDFの文字を読み取れません")

    return unicodedata.normalize("NFKC", text)


# =====================================
# 3. PDF内の裁定残高を解析
# =====================================

NUMBER_PATTERN = (
    r"[▲△+\-－]?\s*[\d,]+"
)


def parse_number(value):

    value = value.replace(",", "")
    value = value.replace(" ", "")

    if value.startswith(("▲", "△")):
        return -int(value[1:])

    if value.startswith("-"):
        return -int(value[1:])

    if value.startswith("－"):
        return -int(value[1:])

    return int(value)


def get_position_values(text, label):

    # 現物ポジションの第2項目以降だけを見る
    section_match = re.search(
        r"2[．.]\s*裁定取引に係る現物ポジション",
        text
    )

    if not section_match:
        # 全角数字などの表記差に対応
        section_match = re.search(
            r"裁定取引に係る現物ポジション",
            text
        )

    if not section_match:
        raise ValueError("現物ポジション欄が見つかりません")

    section = text[section_match.start():]

    # 数字が6個並ぶ行を探す
    pattern = (
        re.escape(label)
        + r"\s*((?:"
        + NUMBER_PATTERN
        + r"\s+){5}"
        + NUMBER_PATTERN
        + r")"
    )

    matches = re.finditer(pattern, section)

    for match in matches:

        numbers = re.findall(
            NUMBER_PATTERN,
            match.group(1)
        )

        if len(numbers) == 6:

            values = [
                parse_number(number)
                for number in numbers
            ]

            return {
                "sell": values[2],
                "buy": values[5],
                "sell_current": values[0],
                "sell_next": values[1],
                "buy_current": values[3],
                "buy_next": values[4]
            }

    raise ValueError(
        label + "の6列データを読み取れません"
    )


# =====================================
# 4. 日別：株数取得
# =====================================

def get_daily_arbitrage():

    pdf_url = get_latest_pdf_url(
        ARBITRAGE_DAILY_URL
    )

    text = download_pdf_text(pdf_url)

    positions = get_position_values(
        text,
        "株数"
    )

    # PDF内の集計対象日を取得
    date_match = re.search(
        r"(\d{4})年(\d{1,2})月(\d{1,2})日現在",
        text
    )

    if not date_match:
        date_match = re.search(
            r"(\d{1,2})月(\d{1,2})日現在",
            text
        )

        if date_match:
            year_match = re.search(
                r"(\d{4})年",
                text
            )

            year = (
                int(year_match.group(1))
                if year_match
                else datetime.now(JST).year
            )

            month, day = map(
                int, date_match.groups()
            )

        else:
            raise ValueError("日別資料の日付を取得できません")

    else:
        year, month, day = map(
            int, date_match.groups()
        )

    date = f"{year:04d}-{month:02d}-{day:02d}"

    return {
        "date": date,
        "unit": "千株",
        "sell": positions["sell"],
        "buy": positions["buy"],
        "sell_current": positions["sell_current"],
        "sell_next": positions["sell_next"],
        "buy_current": positions["buy_current"],
        "buy_next": positions["buy_next"],
        "source": pdf_url
    }


# =====================================
# 5. 週間：金額取得
# =====================================

def get_weekly_arbitrage():

    pdf_url = get_latest_pdf_url(
        ARBITRAGE_WEEKLY_URL
    )

    text = download_pdf_text(pdf_url)

    shares = get_position_values(
        text,
        "株数"
    )

    amounts = get_position_values(
        text,
        "金額"
    )

    date_match = re.search(
        r"(\d{4})年(\d{1,2})月(\d{1,2})日現在",
        text
    )

    if not date_match:
        raise ValueError("週間資料の日付を取得できません")

    year, month, day = map(
        int, date_match.groups()
    )

    date = f"{year:04d}-{month:02d}-{day:02d}"

    return {
        "date": date,
        "share_unit": "千株",
        "amount_unit": "百万円",
        "shares": {
            "sell": shares["sell"],
            "buy": shares["buy"]
        },
        "amounts": {
            "sell": amounts["sell"],
            "buy": amounts["buy"]
        },
        "source": pdf_url
    }


# =====================================
# 6. 裁定残高更新
# =====================================

def update_arbitrage(data):

    arbitrage = data.setdefault(
        "arbitrage",
        {}
    )

    # 日別の株数
    try:

        daily = get_daily_arbitrage()

        arbitrage["daily"] = {
            "date": daily["date"],
            "unit": daily["unit"],
            "buy": daily["buy"],
            "sell": daily["sell"],
            "buy_current": daily["buy_current"],
            "buy_next": daily["buy_next"],
            "sell_current": daily["sell_current"],
            "sell_next": daily["sell_next"],
            "source": daily["source"],
            "status": "取得成功",
            "updatedAt": now_jst()
        }

        arbitrage["status_daily"] = "取得成功"

        print("裁定残高・日別取得成功")
        print("買い残:", daily["buy"], "千株")
        print("売り残:", daily["sell"], "千株")

    except Exception as error:

        arbitrage["status_daily"] = "取得失敗"
        arbitrage["error_daily"] = str(error)

        print(
            "裁定残高・日別取得失敗:",
            repr(error)
        )

    # 週間の金額
    try:

        weekly = get_weekly_arbitrage()

        arbitrage["weekly"] = {
            "date": weekly["date"],
            "share_unit": weekly["share_unit"],
            "amount_unit": weekly["amount_unit"],
            "buy_shares": weekly["shares"]["buy"],
            "sell_shares": weekly["shares"]["sell"],
            "buy_amount": weekly["amounts"]["buy"],
            "sell_amount": weekly["amounts"]["sell"],
            "source": weekly["source"],
            "status": "取得成功",
            "updatedAt": now_jst()
        }

        arbitrage["status_weekly"] = "取得成功"

        print("裁定残高・週間取得成功")
        print(
            "買い残金額:",
            weekly["amounts"]["buy"],
            "百万円"
        )
        print(
            "売り残金額:",
            weekly["amounts"]["sell"],
            "百万円"
        )

    except Exception as error:

        arbitrage["status_weekly"] = "取得失敗"
        arbitrage["error_weekly"] = str(error)

        print(
            "裁定残高・週間取得失敗:",
            repr(error)
        )


# =====================================
# 7. メイン処理
# =====================================

def main():

    print("===== 市場データ更新開始 =====")

    data = load_data()

    # SQ取得
    update_sq(data)

    # 裁定残高取得
    update_arbitrage(data)

    # 更新時刻
    data["updatedAt"] = now_jst()

    # JSON保存
    save_data(data)

    print("===== 市場データ更新終了 =====")


if __name__ == "__main__":
    main()
