import streamlit as st
import pandas as pd
import yfinance as yf
import requests
from bs4 import BeautifulSoup
import datetime

# 設定網頁標題與風格
st.set_page_config(page_title="5S 股票長勝自動化系統", layout="wide")
st.title("🚀  股票長勝法則 - 全自動即時估值與 CCASS 籌碼監控系統")
st.caption("本系統已對接 yfinance API 與 CCASS 爬蟲，實現一鍵自動化數據抓取與 5S 矩陣計算。")

# ==================== 核心功能：自動化數據抓取函數 ====================
# 港股中文名對照表（yfinance 只提供英文公司名；對照表以外顯示英文名）
HK_NAME_MAP = {
    "0005": "匯豐控股", "0016": "新鴻基地產", "0020": "商湯",
    "0330": "思捷環球", "0382": "中滙集團", "0388": "香港交易所",
    "0610": "惠記集團", "0700": "騰訊控股", "0799": "IGG",
    "0811": "新華文軒", "0857": "中國石油股份", "0883": "中國海洋石油",
    "0932": "順騰國際控股", "0941": "中國移動", "1118": "高力集團",
    "1299": "友邦保險", "1358": "普華和順", "1398": "工商銀行",
    "1652": "福森藥業", "1745": "旅橙文化", "1772": "贛鋒鋰業",
    "1817": "慕尚集團", "1890": "中國科培", "2318": "中國平安",
    "2331": "李寧", "2628": "中國人壽", "3998": "波司登",
    "8080": "北亞策略", "9988": "阿里巴巴", "NVDA": "英偉達",
}


def hk_zh_name(ticker_code):
    code = ticker_code.strip().upper().split('.')[0].zfill(4)
    return HK_NAME_MAP.get(code)


def _pos_num(v):
    """只接受 >0 的實數；None / NaN / 0 / 負數一律當 0（yfinance 缺漏值經常係 NaN，唔係 None）"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0
    if f != f or f <= 0:  # NaN 或 <= 0
        return 0
    return f


def _fi_get(fi, *keys):
    """fast_info 兼容讀取：先試 .get，再試 []，再試 attribute"""
    for k in keys:
        try:
            v = fi.get(k)
        except Exception:
            try:
                v = fi[k]
            except Exception:
                v = getattr(fi, k, None)
        if v:
            return v
    return None


@st.cache_data(ttl=3600)
def fetch_financial_data(ticker_code):
    """ 使用 yfinance 抓取財報與即時股價 """
    try:
        stock = yf.Ticker(ticker_code)
        info = stock.info

        comp_name = info.get('longName', '未知公司')
        comp_name_zh = hk_zh_name(ticker_code) or comp_name
        # 注意：yfinance 的 info 經常缺 currentPrice / sharesOutstanding
        # （值為 None 或 NaN 時 dict.get 的預設值唔會生效），要用多重後備
        current_price = _pos_num(info.get('currentPrice')) or _pos_num(info.get('regularMarketPrice'))
        total_shares = _pos_num(info.get('sharesOutstanding')) or _pos_num(info.get('impliedSharesOutstanding'))
        # 後備 1：fast_info（較少缺漏）
        try:
            fi = stock.fast_info
            if not current_price:
                current_price = _pos_num(_fi_get(fi, 'lastPrice', 'last_price'))
            if not total_shares:
                total_shares = _pos_num(_fi_get(fi, 'sharesOutstanding'))
        except Exception:
            pass
        # 後備 2：最近 5 日收市價（跳過 NaN）
        if not current_price:
            try:
                hist = stock.history(period='5d')
                if hist is not None and not hist.empty:
                    closes = hist['Close'].dropna()
                    if not closes.empty:
                        current_price = float(closes.iloc[-1])
            except Exception:
                pass
        # 後備 3：市值 / 股價 推算總股數
        if not total_shares and current_price:
            try:
                mc = _pos_num(info.get('marketCap'))
                if mc:
                    total_shares = mc / current_price
            except Exception:
                pass

        cashflow = stock.cashflow
        balance_sheet = stock.balance_sheet
        income_stmt = stock.income_stmt

        ocf = cashflow.loc['Operating Cash Flow'].iloc[0] if 'Operating Cash Flow' in cashflow.index else 0
        ce = cashflow.loc['Capital Expenditures'].iloc[0] if 'Capital Expenditures' in cashflow.index else 0
        ce = abs(ce)
        
        # 提取淨利潤 (Net Income)
        net_income = income_stmt.loc['Net Income'].iloc[0] if 'Net Income' in income_stmt.index else 0

        equity = balance_sheet.loc['Stockholders Equity'].iloc[0] if 'Stockholders Equity' in balance_sheet.index else 0
        inventory = balance_sheet.loc['Inventory'].iloc[0] if 'Inventory' in balance_sheet.index else 0
        ar = balance_sheet.loc['Receivables'].iloc[0] if 'Receivables' in balance_sheet.index else 0
        cash = balance_sheet.loc['Cash And Cash Equivalents'].iloc[0] if 'Cash And Cash Equivalents' in balance_sheet.index else 0
        total_liability = balance_sheet.loc['Total Liabilities Net Minority Interest'].iloc[0] if 'Total Liabilities Net Minority Interest' in balance_sheet.index else balance_sheet.loc['Total Liabilities'].iloc[0] if 'Total Liabilities' in balance_sheet.index else 0

        return {
            "success": True, "comp_name": comp_name, "comp_name_zh": comp_name_zh, "ticker": ticker_code,
            "current_price": current_price, "total_shares": total_shares,
            "ocf": ocf, "ce": ce, "equity": equity, "inventory": inventory, "ar": ar, "cash": cash, "tl": total_liability,
            "net_income": net_income
        }
    except Exception as e:
        return {"success": False, "error": str(e)}

def _scrape_ccass_single_day(stock_code_5d: str, date_str: str, session: requests.Session) -> list:
    """
    爬取港交所 CCASS 某一天前 N 大參與者持股數據
    date_str: YYYY/MM/DD 格式
    回傳 list of dict: {參與者編號, 名稱, 持股量, 百分比}
    """
    base_url = 'https://www3.hkexnews.hk/sdw/search/searchsdw_c.aspx'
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
    r2 = session.post(base_url, data=post_data,
                      headers={'Referer': base_url}, timeout=25)
    soup2 = BeautifulSoup(r2.text, 'html.parser')

    results = []
    for row in soup2.find_all('tr'):
        tds = row.find_all('td')
        if len(tds) != 5:
            continue
        texts = [td.find('div', class_='mobile-list-body') for td in tds]
        texts = [d.get_text(strip=True) if d else '' for d in texts]
        pid, name, addr, shares_str, pct_str = texts
        if not pid or not shares_str:
            continue
        try:
            shares = int(shares_str.replace(',', ''))
            pct    = float(pct_str.replace('%', ''))
        except ValueError:
            continue
        results.append({'參與者編號': pid, '名稱': name, '持股量': shares, '百分比': pct})
    return results


def _get_last_n_trading_days(n: int) -> list:
    """ 回傳最近 n 個非週末日期（YYYY/MM/DD），由新到舊 """
    days = []
    d = datetime.date.today() - datetime.timedelta(days=1)
    while len(days) < n:
        if d.weekday() < 5:  # 非週末
            days.append(d.strftime('%Y/%m/%d'))
        d -= datetime.timedelta(days=1)
    return days


@st.cache_data(ttl=3600)
def fetch_ccass_data(stock_id: str, top_n: int = 10):
    """
    真實爬取港交所 CCASS 數據，計算近 5 日持股變動
    stock_id: 如 '0700.HK'
    """
    stock_code_5d = stock_id.split('.')[0].zfill(5)
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Accept-Language': 'zh-TW,zh;q=0.9,en;q=0.8',
    })

    try:
        trading_days = _get_last_n_trading_days(7)  # 取 7 天確保有 5 個有數據的交易日
        latest_day   = trading_days[0]
        old_day      = trading_days[4]  # 5 個交易日前

        latest_data = _scrape_ccass_single_day(stock_code_5d, latest_day, session)
        old_data    = _scrape_ccass_single_day(stock_code_5d, old_day, session)

        if not latest_data:
            return {"success": False, "error": f"CCASS 無數據（{latest_day}），可能非交易日或代碼有誤"}

        # 以參與者編號為 key 建立舊數據 dict
        old_map = {r['參與者編號']: r['百分比'] for r in old_data}

        rows = []
        for r in latest_data[:top_n]:
            pid      = r['參與者編號']
            curr_pct = r['百分比']
            prev_pct = old_map.get(pid, curr_pct)  # 若 5 日前沒有則視為不變
            change   = round(curr_pct - prev_pct, 3)

            if change > 0.5:
                trend = "🔥 大幅進貨"
            elif change > 0.1:
                trend = "🟢 主力收貨"
            elif change < -0.1:
                trend = "🔴 散貨"
            else:
                trend = "⚪ 持平"

            rows.append({
                "券商名稱":        r['名稱'],
                "目前持股比例 (%)": curr_pct,
                "近5日變動 (%p)":  change,
                "大戶動向":        trend,
            })

        df_ccass = pd.DataFrame(rows)
        return {"success": True, "data": df_ccass, "date": latest_day, "compare_date": old_day}

    except Exception as e:
        return {"success": False, "error": str(e)}

# ==================== 靠近筍價掃描功能 ====================
@st.cache_data(ttl=1800)
def scan_near_marvelous(ticker_list, threshold_pct):
    """
    批量掃描股票清單，找出當前股價距離筍價在 threshold_pct% 以內的股票
    threshold_pct: 例如 10 表示「股價在筍價的 110% 以內」
    """
    results = []
    for ticker in ticker_list:
        try:
            res = fetch_financial_data(ticker)
            if not res['success']:
                continue
            cp = res['current_price']
            ts = res['total_shares']
            ocf_ = res['ocf']
            ce_ = res['ce']
            eq_ = res['equity']
            inv_ = res['inventory']
            ar_ = res['ar']
            cash_ = res['cash']
            tl_ = res['tl']

            if ts <= 0 or cp <= 0:
                continue

            vdca_ = (0.5 * inv_) + (0.7 * ar_) + cash_
            min_p = (vdca_ - tl_) / ts
            if min_p <= 0:
                continue

            marv_p = min_p * 1.5
            max_p  = marv_p * 2.0
            dist_pct = ((cp - marv_p) / marv_p) * 100   # 負數 = 已低於筍價

            # 只保留「高於筍價但不超過 threshold_pct%」或「已低於筍價」的股票
            if dist_pct <= threshold_pct:
                fcf_ = ocf_ - ce_
                coe_ = (fcf_ / eq_) * 100 if eq_ != 0 else 0
                if dist_pct <= 0:
                    zone = "🔥 已低於筍價"
                elif dist_pct <= 10:
                    zone = "💎 極近筍價 (≤10%)"
                elif dist_pct <= 25:
                    zone = "🟢 接近筍價 (≤25%)"
                else:
                    zone = "🟡 尚有距離 (≤50%)"
                results.append({
                    "股票代碼": ticker,
                    "公司名稱": res['comp_name_zh'],
                    "即時股價 ($)": round(cp, 2),
                    "筍價 ($)": round(marv_p, 2),
                    "打劫價 ($)": round(min_p, 2),
                    "上限價 ($)": round(max_p, 2),
                    "距筍價 (%)": round(dist_pct, 1),
                    "COE (%)": round(coe_, 1),
                    "COE達標": "✅" if coe_ >= 20 else "❌",
                    "區間判斷": zone,
                })
        except Exception:
            continue
    if not results:
        return pd.DataFrame()
    df = pd.DataFrame(results).sort_values("距筍價 (%)")
    return df

# ==================== UI 介面佈局 ====================
st.sidebar.header("🔍 自動化搜尋設定")
input_code = st.sidebar.text_input("輸入港股代碼 (請加 .HK)", "0700.HK")

# ---------- 靠近筍價掃描器 ----------
st.sidebar.markdown("---")
st.sidebar.subheader("🎯 靠近筍價掃描器")
scan_input = st.sidebar.text_area(
    "批量輸入港股代碼（每行一個）",
    "0700.HK\n0941.HK\n1299.HK\n0005.HK\n2318.HK\n1398.HK\n0388.HK\n2628.HK",
    height=160
)
threshold = st.sidebar.slider(
    "篩選距離筍價範圍 (%)",
    min_value=10, max_value=50, value=20, step=5,
    help="例如設 20%，即顯示『股價在筍價 120% 以內』的股票（含已低於筍價）"
)

if st.sidebar.button("🔭 一鍵掃描靠近筍價股票", type="secondary"):
    ticker_list = [t.strip().upper() for t in scan_input.splitlines() if t.strip()]
    if not ticker_list:
        st.sidebar.warning("請輸入至少一個股票代碼")
    else:
        with st.spinner(f"正在掃描 {len(ticker_list)} 支股票，篩選距筍價 {threshold}% 以內…"):
            scan_df = scan_near_marvelous(tuple(ticker_list), threshold)
            st.session_state['scan_df'] = scan_df
            st.session_state['scan_threshold'] = threshold
            st.session_state['scan_triggered'] = True

if st.sidebar.button("📊 一鍵抓取並計算", type="primary"):
    st.session_state['search_triggered'] = True
    with st.spinner('正在從交易所與財報數據庫抓取即時資料中...'):
        fin_res = fetch_financial_data(input_code)
        ccass_res = fetch_ccass_data(input_code)
        st.session_state['fin_res'] = fin_res
        st.session_state['ccass_res'] = ccass_res

# ==================== 掃描結果展示 ====================
if st.session_state.get('scan_triggered'):
    scan_df = st.session_state.get('scan_df', pd.DataFrame())
    thr = st.session_state.get('scan_threshold', 20)
    st.markdown("---")
    st.subheader(f"🎯 靠近筍價掃描結果 — 篩選距筍價 ≤ {thr}% 的股票")
    if scan_df.empty:
        st.warning("未找到符合條件的股票。可能原因：所有股票清算價值為負、數據暫時無法獲取，或距筍價超過設定範圍。")
    else:
        st.success(f"共找到 **{len(scan_df)}** 支股票符合條件，已按距筍價由近至遠排序 ↓")

        # 顏色樣式
        def highlight_zone(row):
            zone = row["區間判斷"]
            if "🔥" in zone:
                return ['background-color: #ffe0e0'] * len(row)
            elif "💎" in zone:
                return ['background-color: #e0f7e9'] * len(row)
            elif "🟢" in zone:
                return ['background-color: #f0fdf0'] * len(row)
            else:
                return ['background-color: #fffde7'] * len(row)

        st.dataframe(
            scan_df.style.apply(highlight_zone, axis=1),
            use_container_width=True,
            height=min(400, 60 + len(scan_df) * 38)
        )

        # 摘要統計
        sc1, sc2, sc3, sc4 = st.columns(4)
        sc1.metric("掃描股票總數", len(st.session_state.get('scan_df', pd.DataFrame())) or "—")
        sc2.metric("🔥 已低於筍價", len(scan_df[scan_df["距筍價 (%)"] <= 0]))
        sc3.metric("💎 極近筍價 ≤10%", len(scan_df[(scan_df["距筍價 (%)"] > 0) & (scan_df["距筍價 (%)"] <= 10)]))
        sc4.metric("✅ COE達標數", len(scan_df[scan_df["COE達標"] == "✅"]))

        with st.expander("📥 下載掃描結果 CSV"):
            csv = scan_df.to_csv(index=False, encoding='utf-8-sig')
            st.download_button(
                label="⬇️ 下載 CSV",
                data=csv,
                file_name=f"5s_scan_{datetime.datetime.now().strftime('%Y%m%d_%H%M')}.csv",
                mime="text/csv"
            )
    st.markdown("---")

if 'search_triggered' in st.session_state and st.session_state['fin_res']['success']:
    data = st.session_state['fin_res']

    current_price = data['current_price']
    total_shares = data['total_shares']
    ocf = data['ocf']
    ce = data['ce']
    equity = data['equity']
    inventory = data['inventory']
    ar = data['ar']
    cash = data['cash']
    total_liability = data['tl']

    fcf = ocf - ce
    coe = (fcf / equity) * 100 if equity != 0 else 0

    # 計算股東權益報酬率 (ROE - Return On Equity)
    net_income = data['net_income']
    roe = (net_income / equity) * 100 if equity != 0 else 0

    # 計算每股資產淨值 (BVPS - Book Value Per Share)
    bvps = equity / total_shares if total_shares > 0 else 0
    pb_ratio = current_price / bvps if bvps > 0 else 0

    vdca = (0.5 * inventory) + (0.7 * ar) + cash
    vdca_tl_diff = vdca - total_liability
    min_price = vdca_tl_diff / total_shares if total_shares > 0 else 0

    marvelous_price = min_price * 1.5 if min_price > 0 else current_price * 0.6
    maximum_price = marvelous_price * 2.0

    st.header(f"{data['comp_name_zh']} ({data['ticker']})")
    st.success(f"已成功自動更新數據！公司名稱: **{data['comp_name_zh']} ({data['ticker']})** | 即時股價: **${current_price}**")

    if current_price <= 0 or total_shares <= 0:
        st.warning("⚠️ yfinance 未能提供即時股價或總股數，BVPS、PB、EPS 及 5S 價格未能準確計算。請稍後再試，或改用另一隻股票。")

    col1, col2 = st.columns([2, 1])

    with col1:
        st.subheader("📊  決策矩陣 (自動計算結果)")
        mc1, mc2, mc3 = st.columns(3)
        mc1.metric("自動計算：自由現金流 (FCF)", f"${fcf:,.0f}")

        coe_pass = "✅ 達標 (Pass)" if coe >= 20 else "❌ 未達標 (Fail)"
        mc2.metric("COE 報酬率 (目標 >20%)", f"{coe:.2f}%", delta=coe_pass)
        mc3.metric("極致安全打劫價 (Min Price)", f"${min_price:.2f}" if min_price > 0 else "—")

        # 添加 BVPS 和 PB 比率顯示
        mb1, mb2, mb3 = st.columns(3)
        mb1.metric("每股資產淨值 (BVPS)", f"${bvps:.2f}" if bvps > 0 else "—")
        pb_status = "⚠️ 無數據" if bvps <= 0 else "✅ 低估" if pb_ratio < 1.0 else "⚠️ 合理" if pb_ratio < 1.5 else "❌ 高估"
        mb2.metric("PB 比率 (目標 <1.0)", f"{pb_ratio:.2f}x" if bvps > 0 else "—", delta=pb_status)
        mb3.metric("股東權益 (Equity)", f"${equity:,.0f}")

        # 添加 ROE 顯示
        rb1, rb2, rb3 = st.columns(3)
        roe_status = "✅ 優秀" if roe >= 15 else "⚠️ 良好" if roe >= 10 else "❌ 需改善"
        rb1.metric("股東權益報酬率 (ROE)", f"{roe:.2f}%", delta=roe_status)
        rb2.metric("淨利潤 (Net Income)", f"${net_income:,.0f}")
        eps = (net_income / total_shares) if total_shares and total_shares > 0 else None
        rb3.metric("每股盈利 (EPS)", f"${eps:.4f}" if eps is not None else "—")

        st.markdown("### 🏷️ 5S 價格驗證與覆核 (Price-Value Verification)")
        price_df = pd.DataFrame({
            "價格層級": ["上限價 (Maximum)", "市場價 (Market)", "筍價 (Marvelous)", "打劫價 (Minimum)"],
            "自動計算股價": [f"${maximum_price:.2f}", f"${current_price:.2f}", f"${marvelous_price:.2f}", f"${min_price:.2f}"],
            "5S 講義決策原則": [
                "對照低風險回報計出的上限，高於此價切勿追高",
                "當前市場交易即時價格",
                "對照目標高回報計出的便宜筍價，具備高安全邊際",
                "清算打劫價 (非流動資產當作 $0 估算)"
            ]
        })
        st.table(price_df)

        st.markdown("### 💡 系統自動投資建議")
        if current_price <= min_price and min_price > 0:
            st.error(f"🔥 **【特大訊號】觸發「打劫法」入市機會！** 當前股價 (${current_price}) 已跌穿清算打劫價 (${min_price:.2f})，非流動資產白送，極具爆發力！")
        elif current_price <= marvelous_price:
            st.success(f"💎 **【優質區間】當前屬於「筍價」範圍。** 若 COE 指標（{coe:.1f}%）同步達標，為長勝法首選佈局時機。")
        elif current_price > maximum_price:
            st.warning(f"⚠️ **【估值過高】已超越「上限價」。** 市場存在非理性溢價，建議耐心靜候回調。")
        else:
            st.info(f"⚖️ **【合理區間】目前處於市場一般價。** 需進一步觀察右側 CCASS 大戶是否在暗中收貨。")

        with st.expander("📂 檢視自動抓取的底層財報原數據"):
            st.json({
                "總股數": total_shares, "經營活動現金流 (OCF)": ocf, "資本開支 (CE)": ce,
                "股東權益 (Equity)": equity, "存貨 (Inventory)": inventory,
                "應收賬款 (AR)": ar, "現金及銀行結餘": cash, "總負債 (TL)": total_liability, "每股資產淨值 (BVPS)": round(bvps, 2), "PB 比率": round(pb_ratio, 2), "股東權益報酬率 (ROE)": round(roe, 2), "每股盈利 (EPS)": round(eps, 4) if eps is not None else None
            })

    with col2:
        st.subheader("🔍 CCASS 大戶動向追蹤")
        ccass_res = st.session_state['ccass_res']
        if not ccass_res['success']:
            st.error(f"CCASS 數據抓取失敗：{ccass_res.get('error')}")
        else:
            ccass_data = ccass_res['data']
            date_label = ccass_res.get('date', '')
            cmp_label  = ccass_res.get('compare_date', '')
            st.caption(f"📅 數據日期：{date_label} ｜ 對比日期：{cmp_label}（真實港交所 CCASS 數據）")
            st.dataframe(ccass_data, use_container_width=True)

            top_n_ratio = ccass_data["目前持股比例 (%)"].sum()
            st.metric(f"前 {len(ccass_data)} 大參與者籌碼集中度", f"{top_n_ratio:.1f}%")

            st.markdown("**📢 CCASS 籌碼自動化綜述：**")
            net_ccass_change = ccass_data["近5日變動 (%p)"].sum()

            if net_ccass_change > 0.4 and current_price <= marvelous_price:
                st.success("🟢 **【籌碼與價值同步確認】** 股價處於便宜「筍價/打劫價」區間，且 CCASS 顯示主力大戶正在大幅淨流入收貨，屬於高勝率訊號！")
            elif net_ccass_change < 0:
                st.warning("⚠️ **【籌碼流出警告】** 主力券商近 5 日整體呈淨賣出狀態，可能存在內部人減持，建議分批建倉。")
            else:
                st.info("⚪ 籌碼面目前處於機構換手階段，集中度穩定，建議持續關注財報公佈。")

elif 'search_triggered' in st.session_state:
    st.error(f"資料抓取失敗。請確保輸入了正確的港股代碼（例如 0700.HK、0941.HK），且 yfinance 伺服器連線正常。錯誤訊息: {st.session_state['fin_res'].get('error')}")
else:
    st.info("💡 請在左側輸入港股代碼（如騰訊 0700.HK 或 中移動 0941.HK），並點擊「一鍵抓取並計算」啟動全自動分析。")
