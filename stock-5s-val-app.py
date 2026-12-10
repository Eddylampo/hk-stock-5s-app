import streamlit as st
import pandas as pd
import yfinance as yf
import requests
from bs4 import BeautifulSoup
import datetime

# 設定網頁標題與風格
st.set_page_config(page_title="5S 股票長勝自動化系統", layout="wide")

# CSS 注入以優化行動端顯示
st.markdown("""
<style>
    .main {
        padding: 1rem;
    }
    .stMetric {
        background-color: #f0f2f6;
        padding: 10px;
        border-radius: 10px;
    }
    @media (max-width: 768px) {
        .stTable {
            font-size: 12px;
        }
    }
</style>
""", unsafe_allow_html=True)

st.title("🚀 5S 股票長勝系統")
st.caption("自動化估值與 CCASS 籌碼監控")

# ==================== 核心功能：自動化數據抓取函數 ====================
@st.cache_data(ttl=3600)
def fetch_financial_data(ticker_code):
    """ 使用 yfinance 抓取財報與即時股價 """
    try:
        stock = yf.Ticker(ticker_code)
        info = stock.info

        comp_name = info.get('longName', '未知公司')
        current_price = info.get('currentPrice', info.get('regularMarketPrice', 0.0))
        total_shares = info.get('sharesOutstanding', 0)

        cashflow = stock.cashflow
        balance_sheet = stock.balance_sheet
        income_stmt = stock.income_stmt

        ocf = cashflow.loc['Operating Cash Flow'].iloc[0] if 'Operating Cash Flow' in cashflow.index else 0
        ce = cashflow.loc['Capital Expenditures'].iloc[0] if 'Capital Expenditures' in cashflow.index else 0
        ce = abs(ce)
        
        net_income = income_stmt.loc['Net Income'].iloc[0] if 'Net Income' in income_stmt.index else 0

        equity = balance_sheet.loc['Stockholders Equity'].iloc[0] if 'Stockholders Equity' in balance_sheet.index else 0
        inventory = balance_sheet.loc['Inventory'].iloc[0] if 'Inventory' in balance_sheet.index else 0
        ar = balance_sheet.loc['Receivables'].iloc[0] if 'Receivables' in balance_sheet.index else 0
        cash = balance_sheet.loc['Cash And Cash Equivalents'].iloc[0] if 'Cash And Cash Equivalents' in balance_sheet.index else 0
        total_liability = balance_sheet.loc['Total Liabilities Net Minority Interest'].iloc[0] if 'Total Liabilities Net Minority Interest' in balance_sheet.index else balance_sheet.loc['Total Liabilities'].iloc[0] if 'Total Liabilities' in balance_sheet.index else 0

        return {
            "success": True, "comp_name": comp_name, "current_price": current_price, "total_shares": total_shares,
            "ocf": ocf, "ce": ce, "equity": equity, "inventory": inventory, "ar": ar, "cash": cash, "tl": total_liability,
            "net_income": net_income
        }
    except Exception as e:
        return {"success": False, "error": str(e)}

def _scrape_ccass_single_day(stock_code_5d: str, date_str: str, session: requests.Session) -> list:
    base_url = 'https://www3.hkexnews.hk/sdw/search/searchsdw_c.aspx'
    try:
        r = session.get(base_url, timeout=15)
        soup = BeautifulSoup(r.text, 'html.parser')
        viewstate = soup.find('input', {'id': '__VIEWSTATE'})['value']
        viewgen   = soup.find('input', {'id': '__VIEWSTATEGENERATOR'})['value']
        today_val = soup.find('input', {'id': 'today'})['value']

        post_data = {
            '__EVENTTARGET': 'btnSearch', '__EVENTARGUMENT': '',
            '__VIEWSTATE': viewstate, '__VIEWSTATEGENERATOR': viewgen,
            'today': today_val, 'sortBy': 'shareholding', 'sortDirection': 'desc',
            'originalShareholdingDate': '', 'alertMsg': '',
            'txtShareholdingDate': date_str,
            'txtStockCode': stock_code_5d, 'txtStockName': '',
            'txtParticipantID': '', 'txtParticipantName': '', 'txtSelPartID': '',
        }
        r2 = session.post(base_url, data=post_data, headers={'Referer': base_url}, timeout=25)
        soup2 = BeautifulSoup(r2.text, 'html.parser')

        results = []
        for row in soup2.find_all('tr'):
            tds = row.find_all('td')
            if len(tds) != 5: continue
            texts = [td.find('div', class_='mobile-list-body') for td in tds]
            texts = [d.get_text(strip=True) if d else '' for d in texts]
            pid, name, addr, shares_str, pct_str = texts
            if not pid or not shares_str: continue
            try:
                shares = int(shares_str.replace(',', ''))
                pct    = float(pct_str.replace('%', ''))
            except ValueError: continue
            results.append({'參與者編號': pid, '名稱': name, '持股量': shares, '百分比': pct})
        return results
    except:
        return []

def _get_last_n_trading_days(n: int) -> list:
    days = []
    d = datetime.date.today() - datetime.timedelta(days=1)
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d.strftime('%Y/%m/%d'))
        d -= datetime.timedelta(days=1)
    return days

@st.cache_data(ttl=3600)
def fetch_ccass_data(stock_id: str, top_n: int = 10):
    stock_code_5d = stock_id.split('.')[0].zfill(5)
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    })
    try:
        trading_days = _get_last_n_trading_days(7)
        latest_day   = trading_days[0]
        old_day      = trading_days[4]
        latest_data = _scrape_ccass_single_day(stock_code_5d, latest_day, session)
        old_data    = _scrape_ccass_single_day(stock_code_5d, old_day, session)
        if not latest_data:
            return {"success": False, "error": "CCASS 無數據"}
        old_map = {r['參與者編號']: r['百分比'] for r in old_data}
        rows = []
        for r in latest_data[:top_n]:
            pid = r['參與者編號']
            curr_pct = r['百分比']
            prev_pct = old_map.get(pid, curr_pct)
            change = round(curr_pct - prev_pct, 3)
            trend = "🔥 大幅進貨" if change > 0.5 else "🟢 主力收貨" if change > 0.1 else "🔴 散貨" if change < -0.1 else "⚪ 持平"
            rows.append({"券商名稱": r['名稱'], "目前持股比例 (%)": curr_pct, "近5日變動 (%p)": change, "大戶動向": trend})
        return {"success": True, "data": pd.DataFrame(rows), "date": latest_day}
    except Exception as e:
        return {"success": False, "error": str(e)}

# ==================== UI 介面 ====================
st.sidebar.header("🔍 搜尋設定")
input_code = st.sidebar.text_input("輸入港股代碼", "0700.HK")

if st.sidebar.button("📊 開始分析", type="primary"):
    with st.spinner('抓取數據中...'):
        fin_res = fetch_financial_data(input_code)
        ccass_res = fetch_ccass_data(input_code)
        
        if fin_res['success']:
            d = fin_res
            fcf = d['ocf'] - d['ce']
            coe = (fcf / d['equity']) * 100 if d['equity'] != 0 else 0
            vdca = (0.5 * d['inventory']) + (0.7 * d['ar']) + d['cash']
            min_p = (vdca - d['tl']) / d['total_shares'] if d['total_shares'] > 0 else 0
            marv_p = min_p * 1.5 if min_p > 0 else d['current_price'] * 0.6
            max_p = marv_p * 2.0
            
            st.header(f"{d['comp_name']} ({input_code})")
            
            c1, c2, c3 = st.columns(3)
            c1.metric("即時股價", f"${d['current_price']:.2f}")
            c2.metric("COE 報酬率", f"{coe:.1f}%", delta="✅" if coe>=20 else "❌")
            c3.metric("打劫價 (Min)", f"${min_p:.2f}")

            st.subheader("🏷️ 5S 價格區間")
            st.table(pd.DataFrame({
                "價格層級": ["上限價 (Max)", "市場價 (Market)", "筍價 (Marv)", "打劫價 (Min)"],
                "價格": [f"${max_p:.2f}", f"${d['current_price']:.2f}", f"${marv_p:.2f}", f"${min_p:.2f}"]
            }))

            if ccass_res['success']:
                st.subheader("🔍 CCASS 大戶動向")
                st.dataframe(ccass_res['data'], use_container_width=True)
            else:
                st.warning("CCASS 數據暫時無法取得")
        else:
            st.error(f"分析失敗: {fin_res.get('error')}")
else:
    st.info("請在左側輸入代碼並點擊開始分析")
