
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


# =====================================
# 共通処理
# =====================================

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
# 2. 最新の裁定取引PDFを探す
# =====================================

def get_latest_daily_pdf():

    response = get_page(DAILY_URL)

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
            r"(\d{4}年\d{1,2}月\d{1,2}日)売買分",
            row_text
        )

        if not date_match:
            continue

        for link in row.find_all("a", href=True):

            href = link["href"].strip()

            if ".pdf" not in href.lower():
                continue

            candidates.append({
                "date_text": date_match.group(1),
                "url": urljoin(DAILY_URL, href)
            })

    if not candidates:
        raise ValueError(
            "JPXから裁定取引PDFを発見できません"
        )

    def date_key(item):
        match = re.search(
            r"(\d{4})年(\d{1,2})月(\d{1,2})日",
            item["date_text"]
        )
        return tuple(map(int, match.groups()))

    candidates.sort(
        key=date_key,
        reverse=True
    )

    result = candidates[0]

    print("裁定取引PDF:", result["url"])
    print("対象日:", result["date_text"])

    return result["url"]


# =====================================
# 3. PDF読み込み
# =====================================

def read_pdf(pdf_url):

    response = requests.get(
        pdf_url,
        headers=HEADERS,
        timeout=TIMEOUT
    )

    response.raise_for_status()

    all_text = []
    all_tables = []

    with pdfplumber.open(
        BytesIO(response.content)
    ) as pdf:

        for page in pdf.pages:

            all_text.append(
                page.extract_text() or ""
            )

            tables = page.extract_tables()

            if tables:
                all_tables.extend(tables)

    text = "\n".join(all_text)

    if not text.strip():
        raise ValueError(
            "PDFから文字を取得できません"
        )

    return text, all_tables


# =====================================
# 4. 数値変換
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
# 5. 裁定残高の表を読み取る
# =====================================

def extract_position_row(tables, label):

    for table in tables:

        if not table:
            continue

        table_text = normalize(
            " ".join(
                str(cell or "")
                for row in table
                for cell in row
            )
        )

        # 売り・買いポジションの両方がある表だけ対象
        if (
            "売りポジション" not in table_text
            or "買いポジション" not in table_text
        ):
            continue

        for row in table:

            if not row:
                continue

            # ラベルがあるセルを探す
            label_index = None

            for index, cell in enumerate(row):

                cell_text = normalize(
                    str(cell or "")
                )

                if label in cell_text:
                    label_index = index
                    break

            if label_index is None:
                continue

            # ラベルより右側の6セルから
            # それぞれ最初の数字だけ取得する
            values = []

            for cell in row[label_index + 1:]:

                if cell is None:
                    continue

                cell_text = unicodedata.normalize(
                    "NFKC",
                    str(cell)
                )

                matches = re.findall(
                    r"[▲△+\-－]?\s*[\d,]+",
                    cell_text
                )

                if not matches:
                    continue

                # 前日比などが同じセルに結合されていても
                # 最初の数字だけを使用する
                values.append(
                    parse_number(matches[0])
                )

            if len(values) != 6:
                continue

            result = {
                "sell_current": values[0],
                "sell_next": values[1],
                "sell": values[2],
                "buy_current": values[3],
                "buy_next": values[4],
                "buy": values[5]
            }

            # 合計と内訳の整合性を検証
            if (
                result["sell_current"]
                + result["sell_next"]
                != result["sell"]
            ):
                print("売り残の合計が不一致:", result)
                continue

            if (
                result["buy_current"]
                + result["buy_next"]
                != result["buy"]
            ):
                print("買い残の合計が不一致:", result)
                continue

            print(
                "裁定残高の読み取り成功:",
                result
            )

            return result

    raise ValueError(
        "裁定ポジション表の6項目を正しく読み取れません"
    )


# =====================================
# 6. 裁定残高の日付
# =====================================

def extract_position_date(text):

    normalized = normalize(text)

    year_match = re.search(
        r"(\d{4})年",
        normalized
    )

    if not year_match:
        raise ValueError(
            "PDFの年を取得できません"
        )

    year = int(year_match.group(1))

    date_match = re.search(
        r"現物ポジション[（(](\d{1,2})月(\d{1,2})日現在[）)]",
        normalized
    )

    if not date_match:
        raise ValueError(
            "裁定残高の基準日を取得できません"
        )

    month, day = map(
        int, date_match.groups()
    )

    return f"{year:04d}-{month:02d}-{day:02d}"


# =====================================
# 7. 日別裁定残高取得
# =====================================

def get_daily_arbitrage():

    pdf_url = get_latest_daily_pdf()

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
# 8. 裁定残高更新
# =====================================

def update_arbitrage(data):

    arbitrage = data.setdefault(
        "arbitrage",
        {}
    )

    try:

        daily = get_daily_arbitrage()

        arbitrage["daily"] = {
            **daily,
            "status": "取得成功",
            "updatedAt": now_jst()
        }

        arbitrage["status_daily"] = "取得成功"

        arbitrage.pop(
            "error_daily",
            None
        )

        print(
            "日別裁定残高取得成功:",
            daily
        )

    except Exception as error:

        arbitrage["status_daily"] = "取得失敗"
        arbitrage["error_daily"] = str(error)

        print(
            "日別裁定残高取得失敗:",
            repr(error)
        )

    # 週次プログラム売買は別統計
    arbitrage["status_weekly"] = "別統計・未取得"

    arbitrage["weekly_note"] = (
        "週次プログラム売買と日次裁定残高は別の統計です。"
    )


# =====================================
# 9. メイン処理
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
