"""
Financial Repression Monitor
=============================
Streamlit app that auto-pulls live data from FRED and Yahoo Finance
and scores each indicator against repression thresholds.

Run:
    streamlit run app.py

Required env var (optional but recommended for higher FRED rate limits):
    FRED_API_KEY=your_key_here   (free at https://fred.stlouisfed.org/docs/api/api_key.html)
"""

import os
import time
import datetime
import warnings
warnings.filterwarnings("ignore")

import streamlit as st
import pandas as pd
import plotly.graph_objects as go
import plotly.express as px

from data_fetcher import fetch_all_indicators, fetch_yf_series, fetch_fred, latest
from indicators   import build_scorecard, build_watchlist, WATCHLIST, CATALYSTS

# ── Regime classifier (two-real-yield engine) ─────────────────────────────────
# Ships as sibling modules alongside data_fetcher.py / indicators.py.
from repression_regime_section import render_regime_section

# ─── Page config ───────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="Markets Dashboard",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ─── Custom CSS (dark theme matching original HTML) ─────────────────────────────
st.markdown("""
<style>
  /* Global */
  html, body, [class*="css"] { font-family: 'IBM Plex Sans', sans-serif; }
  .stApp { background-color: #0d0f12; color: #e8eaf0; }

  /* Hide default Streamlit chrome */
  #MainMenu, footer, header { visibility: hidden; }
  .block-container { padding-top: 1.5rem; padding-bottom: 3rem; max-width: 1100px; }

  /* Section labels */
  .sec-label {
    font-family: 'JetBrains Mono', monospace;
    font-size: 10px; letter-spacing: .1em;
    text-transform: uppercase; color: #5c6475;
    border-bottom: 1px solid #242830;
    padding-bottom: 6px; margin-bottom: 4px;
  }

  /* Score ring card */
  .score-card {
    background: #13161b; border: 1px solid #242830;
    border-radius: 10px; padding: 1.2rem 1.4rem;
  }
  .score-verdict { font-size: 1.1rem; font-weight: 700; color: #d4913a; }
  .score-sub { font-size: .82rem; color: #9aa3b2; margin-top: 4px; line-height: 1.5; }

  /* Indicator cards */
  .ind-card {
    border-radius: 10px; padding: 1rem 1.1rem;
    margin-bottom: 10px;
    border-left-width: 4px; border-left-style: solid;
    background: #13161b; border-top: 1px solid #242830;
    border-right: 1px solid #242830; border-bottom: 1px solid #242830;
  }
  .ind-card.red    { border-left-color: #e05252; }
  .ind-card.amber  { border-left-color: #d4913a; }
  .ind-card.green  { border-left-color: #5a9e47; }

  .ind-name  { font-size: .95rem; font-weight: 600; color: #e8eaf0; }
  .ind-sub   { font-size: .72rem; font-family: monospace; color: #5c6475; margin-top: 1px; }
  .ind-note  { font-size: .78rem; color: #9aa3b2; line-height: 1.55;
               border-top: 1px solid #242830; margin-top: 8px; padding-top: 8px; }

  .badge {
    display: inline-block; font-size: .72rem; font-family: monospace;
    font-weight: 600; padding: 3px 10px; border-radius: 5px;
  }
  .badge-red   { background: #2a1818; color: #e05252; border: 1px solid #3d1f1f; }
  .badge-amber { background: #271d10; color: #d4913a; border: 1px solid #3a2810; }
  .badge-green { background: #152010; color: #5a9e47; border: 1px solid #1c2e14; }

  /* Timeline */
  .tl-item { display: flex; gap: 12px; padding-bottom: 16px; }
  .tl-dot-r { width:20px;height:20px;border-radius:50%;background:#2a1818;
               border:1.5px solid #e05252;color:#e05252;display:flex;
               align-items:center;justify-content:center;font-size:9px;
               font-weight:700;flex-shrink:0;margin-top:2px; }
  .tl-dot-a { width:20px;height:20px;border-radius:50%;background:#271d10;
               border:1.5px solid #d4913a;color:#d4913a;display:flex;
               align-items:center;justify-content:center;font-size:9px;
               font-weight:700;flex-shrink:0;margin-top:2px; }
  .tl-title { font-size:.88rem;font-weight:600;color:#e8eaf0;margin-bottom:3px; }
  .tl-desc  { font-size:.78rem;color:#9aa3b2;line-height:1.55; }

  /* Watch cards */
  .watch-card {
    background:#13161b;border:1px solid #242830;border-radius:10px;
    padding:.9rem 1rem;height:100%;
  }
  .watch-title { font-size:.88rem;font-weight:600;color:#e8eaf0;margin-bottom:2px; }
  .watch-freq  { font-size:.7rem;font-family:monospace;color:#5c6475;margin-bottom:6px; }
  .watch-desc  { font-size:.77rem;color:#9aa3b2;line-height:1.5;margin-bottom:8px; }

  /* Metric boxes */
  .metric-box {
    background:#13161b;border:1px solid #242830;border-radius:10px;
    padding:.9rem 1rem;text-align:center;
  }
  .metric-val  { font-size:1.6rem;font-weight:700;font-family:monospace; }
  .metric-label{ font-size:.72rem;color:#5c6475;text-transform:uppercase;
                 letter-spacing:.06em;margin-top:2px; }

  /* Plotly override */
  .js-plotly-plot .plotly { background: transparent !important; }
</style>
""", unsafe_allow_html=True)


# ─── Helpers ───────────────────────────────────────────────────────────────────

def _resolve_fred_key() -> str:
    """
    Streamlit secrets FIRST, then the environment.

    All three call sites here previously used os.environ.get("FRED_API_KEY","")
    alone. Streamlit Cloud does expose TOP-LEVEL secrets as environment
    variables, so that works for a flat `FRED_API_KEY = "..."` — but it returns
    "" the moment the key is nested under a TOML section, and it bypasses
    st.secrets entirely. The All-Weather repo resolves through
    fred_client.get_api_key(); this repo had three stragglers. Same
    patch-all-consumers class as the flow_score and curve_signal misses.
    """
    try:
        if "FRED_API_KEY" in st.secrets:
            v = str(st.secrets["FRED_API_KEY"]).strip()
            if v:
                return v
    except Exception:
        pass
    return os.environ.get("FRED_API_KEY", "").strip()


def _clip_future(obj):
    """N113 (2026-11-29): no daily bar for a session that has not opened (23/5 trading from 2026-12-06)."""
    try:
        import market_time as _mt
        return _mt.clip_future_bars(obj)
    except (ImportError, AttributeError):   # missing or pre-v1.2 market_time
        return obj


@st.cache_data(ttl=900)
def _live_vix() -> float | None:
    """Current VIX. None on any failure — never a fabricated default."""
    try:
        import yfinance as yf
        h = yf.Ticker("^VIX").history(period="5d")
        h = _clip_future(h)
        return round(float(h["Close"].iloc[-1]), 2) if not h.empty else None
    except Exception:
        return None


@st.cache_data(ttl=900)
def _live_vix_rank() -> float | None:
    """
    VIX percentile within its own trailing 1-year range.

    This is what prices the convexity budget: protection bought in the
    bottom quartile of VIX's own year is dramatically cheaper than the same
    protection after a spike, and the whole point of the vol-priced budget
    is to buy when cheap rather than when frightened.
    """
    try:
        import yfinance as yf
        h = _clip_future(yf.Ticker("^VIX").history(period="1y"))
        if h.empty or len(h) < 60:
            return None
        closes = h["Close"].dropna()
        return round(float((closes <= closes.iloc[-1]).mean()) * 100, 1)
    except Exception:
        return None


def _verdict_subtext(overall, raw: dict) -> str:
    """
    Templated from live data.

    The previous string was frozen and asserted that the Fed-chair transition
    was still PENDING — "the operational trigger arrives May 2026 with the new
    Fed chair appointment". Warsh took office in May 2026, and by the July
    meeting the FOMC had produced three dissents in favour of a HIKE. The
    dashboard's top-line verdict was advertising a catalyst that had already
    fired, in the opposite direction to the one it warned about.
    """
    rpr = raw.get("real_policy_rate")
    tips = raw.get("tips_real_yield")
    bits = ["Every long-run structural precondition for financial repression "
            "remains in place — debt, deficit and net interest are all past "
            "their thresholds."]

    if rpr is None:
        bits.append("The short real policy rate is unavailable, so the primary "
                    "gauge cannot be read — this is a DEGRADED verdict, not a "
                    "benign one.")
    elif rpr < -0.25:
        bits.append(f"The short real policy rate is {rpr:+.2f}% — the front-end "
                    f"liquidation channel is OPEN.")
    elif rpr > 0.25:
        bits.append(f"The short real policy rate is {rpr:+.2f}% — savers are "
                    f"being paid a real return and the primary repression "
                    f"gauge is currently OFF.")
    else:
        bits.append(f"The short real policy rate is {rpr:+.2f}%, inside the "
                    f"\u00b10.25% transition band — the primary gauge is not "
                    f"giving a directional reading, so no sign-dependent "
                    f"regime can be confirmed.")

    if tips is not None and tips > 1.0:
        bits.append(f"DFII10 at {tips:.2f}% is far above the sub-1% level every "
                    f"historical repression episode required: the long end is "
                    f"demanding term and fiscal risk premium, not being "
                    f"suppressed.")
    return " ".join(bits)


def color_hex(status: str) -> str:
    return {"red": "#e05252", "amber": "#d4913a", "green": "#5a9e47"}.get(status, "#9aa3b2")

def badge_html(text: str, status: str) -> str:
    return f'<span class="badge badge-{status}">{text}</span>'

def status_icon(status: str) -> str:
    return {"red": "🔴", "amber": "🟡", "green": "🟢"}.get(status, "⚪")


def make_gauge(score: int) -> go.Figure:
    """Plotly gauge for the overall repression score."""
    fig = go.Figure(go.Indicator(
        mode="gauge+number",
        value=score,
        number={"font": {"size": 36, "color": "#d4913a", "family": "monospace"},
                "suffix": "/10"},
        gauge={
            "axis": {"range": [0, 10], "tickwidth": 1, "tickcolor": "#5c6475",
                     "tickfont": {"color": "#5c6475", "size": 10}},
            "bar":  {"color": "#d4913a", "thickness": 0.25},
            "bgcolor": "#13161b",
            "borderwidth": 0,
            "steps": [
                {"range": [0, 3],  "color": "#152010"},
                {"range": [3, 6],  "color": "#1e1c10"},
                {"range": [6, 8],  "color": "#271d10"},
                {"range": [8, 10], "color": "#2a1818"},
            ],
            "threshold": {
                "line": {"color": "#e05252", "width": 2},
                "thickness": 0.75, "value": 8,
            },
        },
    ))
    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(t=20, b=10, l=20, r=20), height=200,
        font={"color": "#9aa3b2"},
    )
    return fig


def make_history_chart(series: pd.Series, title: str, threshold: float | None,
                       threshold_label: str, color: str = "#4a8fd4",
                       fill: bool = False) -> go.Figure:
    """
    Line chart with an optional horizontal threshold line.
    threshold=None skips the threshold line entirely (used for KRE price chart).
    fill=True adds a subtle area fill under the line — fills to min value, not zero,
    so price charts don't collapse the y-axis.
    """
    fig = go.Figure()

    vals = series.dropna().values
    idx  = series.dropna().index

    # Subtle fill under line — use "tonexty" against a transparent baseline
    # so the y-axis stays anchored to the data range, not to zero
    if fill:
        y_min = float(vals.min()) * 0.97   # baseline just below data
        fig.add_trace(go.Scatter(
            x=idx, y=[y_min] * len(idx),
            line=dict(width=0), showlegend=False,
            hoverinfo="skip",
        ))
        fig.add_trace(go.Scatter(
            x=idx, y=vals,
            fill="tonexty",
            fillcolor=f"rgba({_hex_to_rgb(color)},0.10)",
            line=dict(color=color, width=1.5),
            name=title, hovertemplate="%{y:.2f}<extra></extra>",
        ))
    else:
        fig.add_trace(go.Scatter(
            x=idx, y=vals,
            line=dict(color=color, width=1.5),
            name=title, hovertemplate="%{y:.2f}<extra></extra>",
        ))

    # Only add threshold line when a real value is provided
    if threshold is not None:
        fig.add_hline(
            y=threshold,
            line_dash="dot", line_color="#e05252", line_width=1.5,
            annotation_text=f"  {threshold_label}",
            annotation_font_color="#e05252", annotation_font_size=10,
        )

    # Lock y-axis range to data — prevents threshold line from distorting scale
    y_pad = (vals.max() - vals.min()) * 0.08 if len(vals) > 1 else 1
    y_range = [vals.min() - y_pad, vals.max() + y_pad]

    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(t=10, b=30, l=40, r=20), height=220,
        showlegend=False,
        xaxis=dict(showgrid=False, tickfont=dict(color="#5c6475", size=10),
                   linecolor="#242830"),
        yaxis=dict(gridcolor="#1a1e25", tickfont=dict(color="#5c6475", size=10),
                   linecolor="#242830", range=y_range),
        hovermode="x unified",
    )
    return fig


def _hex_to_rgb(h: str) -> str:
    h = h.lstrip("#")
    return ",".join(str(int(h[i:i+2], 16)) for i in (0, 2, 4))


# ─── Yield Curve & Credit Conditions section ──────────────────────────────────

def _fetch_fred_inline(series_id: str, start_date: str = "2000-01-01") -> pd.Series:
    """
    Inline FRED fetch with session-state caching, mirroring the pattern already
    used for H.4.1 balance sheet series. Keeps a dedicated cache key per series
    so this section doesn't collide with the main indicator_data cache.
    """
    cache_key = f"fred_extra_{series_id}"
    if cache_key in st.session_state:
        return st.session_state[cache_key]

    fred_key = _resolve_fred_key()
    try:
        s = fetch_fred(series_id, fred_key, start_date)
    except Exception:
        s = pd.Series(dtype=float)

    st.session_state[cache_key] = s
    return s


def yield_curve_credit_section(raw: dict):
    """
    2s10s spread history (with NBER recession shading) + investment-grade vs.
    high-yield credit spread comparison. Fetched inline via FRED so this section
    has no dependency on data_fetcher.py / indicators.py being modified.
    """
    st.markdown("**Yield curve & credit conditions**")
    st.markdown(
        "<span style='color:#9aa3b2;font-size:.82rem;'>"
        "The 2s10s spread is the most-watched recession signal in macro — every U.S. recession "
        "since the 1970s was preceded by an inversion (2-yr yield &gt; 10-yr yield). "
        "Credit spreads show whether bond investors are demanding more compensation for risk."
        "</span>",
        unsafe_allow_html=True
    )
    st.markdown("<br>", unsafe_allow_html=True)

    cc1, cc2 = st.columns(2)

    # ── 2s10s spread with recession shading ────────────────────────────────────
    with cc1:
        st.markdown("**2s10s Spread (10-yr minus 2-yr)**")

        t2_series  = raw.get("treasury_2y_series",  pd.Series(dtype=float))
        t10_series = raw.get("treasury_10y_series", pd.Series(dtype=float))

        if t2_series is not None and t10_series is not None and \
           len(t2_series) > 0 and len(t10_series) > 0:

            spread = (t10_series - t2_series).dropna()
            spread = spread.tail(1260)  # ~5y of trading days

            recession = _fetch_fred_inline("USREC", "2019-01-01")

            fig = go.Figure()

            # Recession shading (USREC is 0/1; shade where value == 1)
            if recession is not None and len(recession) > 0:
                rec = recession.dropna()
                rec = rec[rec.index >= spread.index.min()] if len(spread) > 0 else rec
                in_rec = False
                start = None
                for dt_, val in rec.items():
                    if val >= 0.5 and not in_rec:
                        in_rec = True
                        start = dt_
                    elif val < 0.5 and in_rec:
                        in_rec = False
                        fig.add_vrect(x0=start, x1=dt_,
                                      fillcolor="rgba(224,82,82,0.10)",
                                      line_width=0, layer="below")
                if in_rec and start is not None:
                    fig.add_vrect(x0=start, x1=rec.index.max(),
                                  fillcolor="rgba(224,82,82,0.10)",
                                  line_width=0, layer="below")

            spread_color = "#5a9e47" if spread.iloc[-1] >= 0 else "#e05252"
            fig.add_trace(go.Scatter(
                x=spread.index, y=spread.values,
                line=dict(color=spread_color, width=1.8),
                fill="tozeroy",
                fillcolor=f"rgba({_hex_to_rgb(spread_color)},0.12)",
                hovertemplate="2s10s: %{y:.2f}%<extra></extra>",
                showlegend=False,
            ))
            fig.add_hline(y=0, line_dash="dot", line_color="#5c6475", line_width=1)

            fig.update_layout(
                paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                margin=dict(t=10, b=30, l=40, r=20), height=240,
                showlegend=False,
                xaxis=dict(showgrid=False, tickfont=dict(color="#5c6475", size=10),
                           linecolor="#242830"),
                yaxis=dict(gridcolor="#1a1e25", tickfont=dict(color="#5c6475", size=10),
                           linecolor="#242830", ticksuffix="%"),
                hovermode="x unified",
            )
            st.plotly_chart(fig, use_container_width=True,
                            config={"displayModeBar": False})
            st.markdown(
                "<span style='font-size:.72rem;color:#5c6475;'>"
                "Shaded bands = NBER recession periods (FRED: USREC). "
                "Below the dotted zero line = inverted curve."
                "</span>", unsafe_allow_html=True
            )
        else:
            st.markdown(
                '<div style="background:#13161b;border:1px solid #242830;border-radius:10px;'
                'padding:2rem;text-align:center;color:#5c6475;font-size:.8rem;">'
                'Treasury yield series unavailable — check FRED connection</div>',
                unsafe_allow_html=True
            )

    # ── IG vs HY credit spreads ──────────────────────────────────────────────────
    with cc2:
        st.markdown("**Credit Spreads — Investment Grade vs. High Yield**")

        ig_series = _fetch_fred_inline("BAMLC0A0CM", "2019-01-01")    # IG OAS
        hy_series = raw.get("hy_spread_series", pd.Series(dtype=float))
        if hy_series is None or len(hy_series) == 0:
            hy_series = _fetch_fred_inline("BAMLH0A0HYM2", "2019-01-01")

        if (ig_series is not None and len(ig_series) > 0) or \
           (hy_series is not None and len(hy_series) > 0):

            fig2 = go.Figure()
            if hy_series is not None and len(hy_series) > 0:
                hy_trim = hy_series.dropna().tail(1260)
                fig2.add_trace(go.Scatter(
                    x=hy_trim.index, y=hy_trim.values,
                    name="High Yield OAS",
                    line=dict(color="#e05252", width=1.8),
                    hovertemplate="HY OAS: %{y:.2f}%<extra></extra>",
                ))
            if ig_series is not None and len(ig_series) > 0:
                ig_trim = ig_series.dropna().tail(1260)
                fig2.add_trace(go.Scatter(
                    x=ig_trim.index, y=ig_trim.values,
                    name="Investment Grade OAS",
                    line=dict(color="#4a8fd4", width=1.8),
                    yaxis="y2",
                    hovertemplate="IG OAS: %{y:.2f}%<extra></extra>",
                ))

            hy_vals = hy_series.dropna().tail(1260).values if hy_series is not None and len(hy_series) > 0 else []
            ig_vals = ig_series.dropna().tail(1260).values if ig_series is not None and len(ig_series) > 0 else []

            fig2.update_layout(
                paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                margin=dict(t=10, b=30, l=40, r=45), height=240,
                showlegend=True,
                legend=dict(orientation="h", yanchor="bottom", y=1.01,
                           xanchor="left", x=0, font=dict(color="#9aa3b2", size=10),
                           bgcolor="rgba(0,0,0,0)"),
                xaxis=dict(showgrid=False, tickfont=dict(color="#5c6475", size=10),
                           linecolor="#242830"),
                yaxis=dict(title="HY OAS (%)", title_font=dict(color="#e05252", size=10),
                           gridcolor="#1a1e25", tickfont=dict(color="#5c6475", size=10),
                           linecolor="#242830", ticksuffix="%",
                           range=[0, max(hy_vals.max() * 1.15, 6)] if len(hy_vals) else None),
                yaxis2=dict(title="IG OAS (%)", title_font=dict(color="#4a8fd4", size=10),
                           overlaying="y", side="right", showgrid=False,
                           tickfont=dict(color="#5c6475", size=10),
                           linecolor="#242830", ticksuffix="%",
                           range=[0, max(ig_vals.max() * 1.4, 2)] if len(ig_vals) else None),
                hovermode="x unified",
            )
            st.plotly_chart(fig2, use_container_width=True,
                            config={"displayModeBar": False})
            st.markdown(
                "<span style='font-size:.72rem;color:#5c6475;'>"
                "Widening spreads = credit stress / risk-off. HY widens faster and harder "
                "than IG in a downturn — watch for divergence between the two."
                "</span>", unsafe_allow_html=True
            )
        else:
            st.markdown(
                '<div style="background:#13161b;border:1px solid #242830;border-radius:10px;'
                'padding:2rem;text-align:center;color:#5c6475;font-size:.8rem;">'
                'Credit spread data unavailable — check FRED connection</div>',
                unsafe_allow_html=True
            )


# ─── Dollar, Debt & Gold Confirmation section ─────────────────────────────────

def dollar_debt_gold_section(raw: dict):
    """
    Three live panels added for the DXY/real-yield/gold-gate/auction-demand
    signal set:
      1) DXY vs. 10-yr real yield (DFII10) overlay — watch for the two lines
         decoupling (yields up, dollar down = debt-confidence risk).
      2) Treasury 10-yr auction bid-to-cover trend — leading indicator of
         auction demand weakening.
      3) Gold repression-confirmation gate status — fundamental gate (real yield/breakeven)
         + price gate (GLD 50d/200d MA) combined readout.
    All three also feed the Scorecard tab via score_dollar_divergence(),
    score_auction_demand(), and score_gold_momentum_gate() in indicators.py.
    """
    st.markdown("**Dollar, debt & gold confirmation**")
    st.markdown(
        "<span style='color:#9aa3b2;font-size:.82rem;'>"
        "Normally a higher US real yield pulls in foreign capital and supports the dollar. "
        "When yields rise while DXY falls, it's a sign the market is pricing debt-confidence "
        "risk into the term premium rather than growth or Fed policy. Auction demand and the "
        "gold repression-confirmation gate are the confirming signals to watch alongside it."
        "</span>",
        unsafe_allow_html=True
    )
    st.markdown("<br>", unsafe_allow_html=True)

    dc1, dc2 = st.columns(2)

    # ── DXY vs. 10-yr real yield overlay ───────────────────────────────────────
    with dc1:
        st.markdown("**DXY vs. 10-yr Real Yield (DFII10)**")

        dxy_series  = raw.get("dxy_series",          pd.Series(dtype=float))
        real_series = raw.get("tips_real_yield_series", pd.Series(dtype=float))

        if len(dxy_series) > 0 and len(real_series) > 0:
            dxy_trim  = dxy_series.dropna().tail(1260)
            real_trim = real_series.dropna().tail(1260)

            fig = go.Figure()
            fig.add_trace(go.Scatter(
                x=dxy_trim.index, y=dxy_trim.values,
                name="DXY", line=dict(color="#9aa3b2", width=1.8),
                hovertemplate="DXY: %{y:.2f}<extra></extra>",
            ))
            fig.add_trace(go.Scatter(
                x=real_trim.index, y=real_trim.values,
                name="10-yr Real Yield (DFII10)", yaxis="y2",
                line=dict(color="#4a8fd4", width=1.8),
                hovertemplate="Real yield: %{y:.2f}%<extra></extra>",
            ))
            fig.update_layout(
                paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                margin=dict(t=10, b=30, l=45, r=45), height=240,
                legend=dict(orientation="h", yanchor="bottom", y=1.01,
                           xanchor="left", x=0, font=dict(color="#9aa3b2", size=10),
                           bgcolor="rgba(0,0,0,0)"),
                xaxis=dict(showgrid=False, tickfont=dict(color="#5c6475", size=10),
                           linecolor="#242830"),
                yaxis=dict(title="DXY", title_font=dict(color="#9aa3b2", size=10),
                           gridcolor="#1a1e25", tickfont=dict(color="#5c6475", size=10),
                           linecolor="#242830"),
                yaxis2=dict(title="Real yield (%)", title_font=dict(color="#4a8fd4", size=10),
                           overlaying="y", side="right", showgrid=False,
                           tickfont=dict(color="#5c6475", size=10),
                           linecolor="#242830", ticksuffix="%"),
                hovermode="x unified",
            )
            st.plotly_chart(fig, use_container_width=True,
                            config={"displayModeBar": False})

            dxy_chg = raw.get("dxy_20d_change_pct")
            if dxy_chg is not None:
                clr = "#e05252" if dxy_chg < -1.5 else "#9aa3b2"
                st.markdown(
                    f"<span style='font-size:.72rem;color:#5c6475;'>"
                    f"DXY 20-trading-day change: <b style='color:{clr};'>{dxy_chg:+.1f}%</b>. "
                    "Lines decoupling (real yield rising, DXY falling) = debt-confidence signal, "
                    "not a normal growth/policy move."
                    "</span>", unsafe_allow_html=True
                )
        else:
            st.markdown(
                '<div style="background:#13161b;border:1px solid #242830;border-radius:10px;'
                'padding:2rem;text-align:center;color:#5c6475;font-size:.8rem;">'
                'DXY or real yield series unavailable — check network/FRED connection</div>',
                unsafe_allow_html=True
            )

    # ── Treasury 10-yr auction bid-to-cover trend ──────────────────────────────
    with dc2:
        st.markdown("**10-yr Note Auction Bid-to-Cover**")

        btc_series = raw.get("auction_10y_btc_series", pd.Series(dtype=float))

        if len(btc_series) > 0:
            colors = ["#e05252" if v < 2.0 else "#d4913a" if v < 2.3 else "#5a9e47"
                     for v in btc_series.values]
            fig2 = go.Figure()
            fig2.add_trace(go.Bar(
                x=[d.strftime("%b %y") for d in btc_series.index],
                y=btc_series.values,
                marker_color=colors,
                hovertemplate="B/C: %{y:.2f}<extra></extra>",
            ))
            fig2.add_hline(y=2.3, line_dash="dot", line_color="#5c6475", line_width=1,
                           annotation_text="  healthy: 2.3+",
                           annotation_font_color="#5c6475", annotation_font_size=10)
            fig2.update_layout(
                paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                margin=dict(t=10, b=30, l=40, r=20), height=240,
                showlegend=False,
                xaxis=dict(showgrid=False, tickfont=dict(color="#5c6475", size=9),
                           linecolor="#242830"),
                yaxis=dict(title="Bid-to-cover", title_font=dict(color="#9aa3b2", size=10),
                           gridcolor="#1a1e25", tickfont=dict(color="#5c6475", size=10),
                           linecolor="#242830"),
            )
            st.plotly_chart(fig2, use_container_width=True,
                            config={"displayModeBar": False})
            st.markdown(
                "<span style='font-size:.72rem;color:#5c6475;'>"
                "Source: U.S. Treasury Fiscal Data API. Below 2.3 = softening demand, "
                "below 2.0 = genuinely weak auction — a leading debt-sustainability signal."
                "</span>", unsafe_allow_html=True
            )
        else:
            st.markdown(
                '<div style="background:#13161b;border:1px solid #242830;border-radius:10px;'
                'padding:2rem;text-align:center;color:#5c6475;font-size:.8rem;">'
                'Auction data unavailable — Treasury Fiscal Data API may be unreachable</div>',
                unsafe_allow_html=True
            )

    # ── Gold repression-confirmation gate readout ─────────────────────────────────────────────
    st.markdown("<br>", unsafe_allow_html=True)
    st.markdown("**Gold repression-confirmation gate**")

    gld = raw.get("wealth_GLD_series", pd.Series(dtype=float))
    tips = raw.get("tips_real_yield")
    be_series = raw.get("breakeven_series", pd.Series(dtype=float))

    if len(gld.dropna()) >= 200 and tips is not None:
        g = gld.dropna()
        ma50, ma200 = float(g.tail(50).mean()), float(g.tail(200).mean())
        price_gate = ma50 > ma200
        be_rising = None
        if len(be_series.dropna()) >= 11:
            be = be_series.dropna()
            be_rising = be.iloc[-1] > be.iloc[-11]
        fundamental_gate = (tips < 1.5) and bool(be_rising)
        both = fundamental_gate and price_gate

        g1, g2, g3 = st.columns(3)
        for col, label, is_open, detail in [
            (g1, "Fundamental gate", fundamental_gate,
             f"Real yield {tips:.2f}% (<1.5 needed), breakevens {'rising' if be_rising else 'flat/falling'}"),
            (g2, "Price gate", price_gate,
             f"GLD 50d ${ma50:.2f} {'>' if price_gate else '<'} 200d ${ma200:.2f}"),
            (g3, "Combined", both,
             "Both open — confirmed signal" if both else "Not fully confirmed"),
        ]:
            clr = "#e05252" if is_open else "#5a9e47"
            state = "OPEN" if is_open else "closed"
            col.markdown(
                f'<div style="background:#13161b;border:1px solid #242830;'
                f'border-radius:8px;padding:.65rem .85rem;text-align:center;">'
                f'<div style="font-size:1rem;font-weight:700;color:{clr};">{state}</div>'
                f'<div style="font-size:.7rem;color:#9aa3b2;margin-top:2px;">{label}</div>'
                f'<div style="font-size:.65rem;color:#5c6475;margin-top:4px;">{detail}</div>'
                f'</div>',
                unsafe_allow_html=True
            )
    else:
        st.markdown(
            '<div style="background:#13161b;border:1px solid #242830;border-radius:10px;'
            'padding:1.2rem;text-align:center;color:#5c6475;font-size:.8rem;">'
            'Gold gate unavailable — need 200+ days of GLD price history and a real yield reading</div>',
            unsafe_allow_html=True
        )


# ─── ACM Term Premium section (manual CSV upload) ─────────────────────────────

def _parse_acm_term_premium_csv(file) -> pd.DataFrame | None:
    """
    Parses the NY Fed's ACM Term Premium CSV (downloaded manually from
    newyorkfed.org/research/data_indicators/term-premia-tabs).

    Expected format: a DATE column plus ACMY01..ACMY10 (fitted yields),
    ACMTP01..ACMTP10 (term premia), ACMRNY01..ACMRNY10 (risk-neutral yields).
    Falls back to a looser column match if the NY Fed changes header naming.
    """
    try:
        df = pd.read_csv(file)
    except Exception:
        return None

    # Find the date column
    date_col = None
    for c in df.columns:
        if str(c).strip().upper() in ("DATE", "DATES"):
            date_col = c
            break
    if date_col is None:
        date_col = df.columns[0]

    df[date_col] = pd.to_datetime(df[date_col], errors="coerce")
    df = df.dropna(subset=[date_col]).set_index(date_col).sort_index()

    # Find the 10-yr term premium column (standard name: ACMTP10)
    tp10_col = None
    for c in df.columns:
        c_clean = str(c).strip().upper()
        if c_clean == "ACMTP10":
            tp10_col = c
            break
    if tp10_col is None:
        # Loose fallback — any column containing both "TP" and "10"
        candidates = [c for c in df.columns if "TP" in str(c).upper() and "10" in str(c)]
        tp10_col = candidates[0] if candidates else None

    if tp10_col is None:
        return None

    out = pd.DataFrame({"term_premium_10y": pd.to_numeric(df[tp10_col], errors="coerce")})
    out = out.dropna()
    return out if len(out) > 0 else None


def term_premium_section():
    """
    ACM 10-yr Term Premium — manual CSV upload, since the NY Fed does not
    expose a clean public API for this series (CSV-only, updated weekly).
    Decomposes the 10-yr yield into Fed-expectation vs. term-premium components.
    """
    st.markdown("**10-yr Term Premium (NY Fed ACM Model)**")
    st.markdown(
        "<span style='color:#9aa3b2;font-size:.82rem;'>"
        "Isolates how much of the 10-yr yield is compensation for duration risk, versus "
        "the market's expected path of short-term rates. Rising term premium with a stable "
        "Fed outlook signals the market wants more compensation for buying long bonds — often "
        "tied to fiscal/issuance concerns rather than Fed policy."
        "</span>",
        unsafe_allow_html=True
    )

    with st.expander("📤 Upload ACM Term Premium CSV", expanded=("term_premium_df" not in st.session_state)):
        st.markdown(
            "<span style='font-size:.78rem;color:#9aa3b2;'>"
            "No public API exists for this series — download the CSV directly from the NY Fed, then upload it here. "
            "It updates roughly weekly.<br>"
            "<a href='https://www.newyorkfed.org/research/data_indicators/term-premia-tabs#/interactive' "
            "style='color:#4a8fd4;'>Get the CSV from the NY Fed →</a>"
            "</span>",
            unsafe_allow_html=True
        )
        uploaded = st.file_uploader(
            "ACM Term Premium CSV", type=["csv"], key="acm_csv_upload",
            label_visibility="collapsed",
        )
        if uploaded is not None:
            parsed = _parse_acm_term_premium_csv(uploaded)
            if parsed is not None:
                st.session_state["term_premium_df"] = parsed
                st.success(f"✅ Loaded {len(parsed)} rows — latest: "
                          f"{parsed.index[-1].date()} = {parsed['term_premium_10y'].iloc[-1]:+.2f}%")
            else:
                st.error(
                    "❌ Couldn't find a 10-yr term premium column (expected `ACMTP10`). "
                    "Check that this is the unmodified CSV from the NY Fed site."
                )

    tp_df = st.session_state.get("term_premium_df")
    if tp_df is not None and len(tp_df) > 0:
        tp_trim = tp_df["term_premium_10y"].tail(1260)
        latest_tp = tp_trim.iloc[-1]
        tp_color = "#e05252" if latest_tp > 1.0 else "#d4913a" if latest_tp > 0 else "#5a9e47"

        m1, m2 = st.columns([1, 3])
        with m1:
            st.markdown(
                f'<div class="metric-box">'
                f'<div class="metric-val" style="color:{tp_color};">{latest_tp:+.2f}%</div>'
                f'<div class="metric-label">10-yr Term Premium</div>'
                f'</div>', unsafe_allow_html=True
            )
        with m2:
            fig = make_history_chart(
                tp_trim, "10-yr Term Premium (ACM)", 0.0,
                "Zero line — negative = market subsidizing duration", "#c76bdb"
            )
            st.plotly_chart(fig, use_container_width=True,
                            config={"displayModeBar": False})
        st.markdown(
            f"<span style='font-size:.72rem;color:#5c6475;'>"
            f"Data as of {tp_trim.index[-1].date()} · Source: NY Fed ACM model (manual upload, not auto-refreshed)"
            f"</span>", unsafe_allow_html=True
        )
    else:
        st.markdown(
            '<div style="background:#13161b;border:1px solid #242830;border-radius:10px;'
            'padding:1.5rem;text-align:center;color:#5c6475;font-size:.8rem;">'
            'Upload the ACM CSV above to see the term premium chart</div>',
            unsafe_allow_html=True
        )


# ─── Main App ─────────────────────────────────────────────────────────────────

def main():
    # ── Header ────────────────────────────────────────────────────────────────
    st.markdown('<p class="sec-label">Macro research · Regime classification &amp; portfolio construction</p>',
                unsafe_allow_html=True)

    col_title, col_refresh = st.columns([6, 1])
    with col_title:
        try:
            import dashboard_links as _dl
            _dl.render_nav(st, "markets")
        except Exception:
            pass
        st.markdown("## Markets Dashboard")
        st.markdown(
            "<span style='color:#9aa3b2;font-size:.88rem;'>"
            "Live data from FRED &amp; Yahoo Finance · Names the macro regime "
            "across four axes — rates, credit, growth, valuation — and maps it "
            "to a portfolio construction"
            "</span>", unsafe_allow_html=True
        )
    with col_refresh:
        st.markdown("<br>", unsafe_allow_html=True)
        refresh = st.button("🔄 Refresh data", use_container_width=True)

    st.markdown("---")

    # ── FRED API key notice ────────────────────────────────────────────────────
    fred_key = _resolve_fred_key()
    if not fred_key:
        st.info(
            "💡 **Optional:** Set a `FRED_API_KEY` environment variable for higher rate limits. "
            "Get a free key at [fred.stlouisfed.org](https://fred.stlouisfed.org/docs/api/api_key.html). "
            "The app works without it using public FRED endpoints.",
            icon=None,
        )

    # ── Data fetch (cached 1 hour) ─────────────────────────────────────────────
    cache_key = "indicator_data"
    cache_ts   = "indicator_ts"
    TTL = 3600  # seconds

    now = time.time()

    # Invalidate cache if it's missing H.4.1 balance sheet keys
    # (happens when app was deployed before that fetch block was added)
    cached_raw = st.session_state.get(cache_key, {})
    bs_missing = "bs_total_assets_latest" not in cached_raw

    if refresh or cache_key not in st.session_state or bs_missing or \
       (now - st.session_state.get(cache_ts, 0)) > TTL:
        reason = ("missing H.4.1 keys" if bs_missing else
                  "manual refresh"     if refresh    else "TTL expired / first load")
        with st.spinner(f"Fetching live data from FRED & Yahoo Finance… ({reason})"):
            try:
                raw = fetch_all_indicators(fred_api_key=fred_key)
                st.session_state[cache_key] = raw
                st.session_state[cache_ts]  = now
            except Exception as e:
                st.error(f"Data fetch error: {e}")
                st.stop()

    raw = st.session_state[cache_key]

    # ── Build scorecard ────────────────────────────────────────────────────────
    scorecard = build_scorecard(raw)
    overall   = scorecard["overall_score"]
    indicators = scorecard["indicators"]

    # ── Top KPI row ────────────────────────────────────────────────────────────
    # ET, with an explicit zone label. fromtimestamp() without a tz returns
    # SERVER-local time — UTC on Streamlit Community Cloud — so this card
    # previously showed a timestamp 4-5 hours off from what a US reader
    # assumed, on a dashboard whose entire staleness discipline depends on
    # knowing when a number was captured.
    try:
        import market_time as _mt
        updated_str = _mt.fmt_et(
            datetime.datetime.fromtimestamp(
                st.session_state.get(cache_ts, now), datetime.timezone.utc))
    except Exception:
        updated_str = datetime.datetime.fromtimestamp(
            st.session_state.get(cache_ts, now)
        ).strftime("%b %d, %Y  %I:%M %p")

    kpi_cols = st.columns([2, 2, 2, 2, 3])
    kpis = [
        ("Debt / GDP",          raw.get("debt_gdp_pct", "N/A"),     "%",  "#e05252"),
        ("10-yr TIPS Real Yld", raw.get("tips_real_yield", "N/A"),  "%",  "#d4913a"),
        ("Real Policy Rate",    raw.get("real_policy_rate", "N/A"), "%",  "#d4913a"),
        ("HY Credit Spread",    raw.get("hy_spread", "N/A"),        "%",  "#5a9e47"),
    ]
    for col, (label, val, unit, clr) in zip(kpi_cols[:4], kpis):
        with col:
            val_str = f"{val:.2f}{unit}" if isinstance(val, float) else str(val)
            st.markdown(
                f'<div class="metric-box">'
                f'<div class="metric-val" style="color:{clr};">{val_str}</div>'
                f'<div class="metric-label">{label}</div>'
                f'</div>', unsafe_allow_html=True
            )
    with kpi_cols[4]:
        st.markdown(
            f'<div class="metric-box">'
            f'<div style="font-size:.7rem;color:#5c6475;text-transform:uppercase;letter-spacing:.06em;">Last updated</div>'
            f'<div style="font-size:.95rem;font-weight:600;color:#e8eaf0;margin-top:4px;">{updated_str}</div>'
            f'<div style="font-size:.7rem;color:#5c6475;margin-top:2px;">Auto-refreshes every hour</div>'
            f'</div>', unsafe_allow_html=True
        )

    st.markdown("<br>", unsafe_allow_html=True)

    # ── Score gauge + summary ──────────────────────────────────────────────────
    g_col, s_col = st.columns([1, 2])
    with g_col:
        st.plotly_chart(make_gauge(overall), use_container_width=True,
                        config={"displayModeBar": False})
    with s_col:
        triggered = sum(1 for ind in indicators if ind["status"] == "red")
        watching  = sum(1 for ind in indicators if ind["status"] == "amber")
        clear     = sum(1 for ind in indicators if ind["status"] == "green")

        st.markdown("<br>", unsafe_allow_html=True)
        st.markdown(
            f'<div class="score-card">'
            f'<div class="score-verdict">{"STRUCTURALLY PRIMED — MECHANISTICALLY INCOMPLETE" if overall >= 6 else "ELEVATED" if overall >= 4 else "LOW RISK"}</div>'
            f'<div class="score-sub">{_verdict_subtext(overall, raw)}</div>'
            f'<br>'
            f'<span style="margin-right:16px;">🔴 <b>{triggered}</b> breached</span>'
            f'<span style="margin-right:16px;">🟡 <b>{watching}</b> watching</span>'
            f'<span>🟢 <b>{clear}</b> clear</span>'
            f'</div>', unsafe_allow_html=True
        )

    st.markdown("---")

    # ── Tabs: Scorecard | Charts | Timeline | Watchlist ───────────────────────
    # v4 RESTRUCTURE: the regime classifier is now the CENTREPIECE, not tab 7.
    # This dashboard was architected to answer one question — "how close are we
    # to financial repression?" — with the classifier bolted on later. A macro
    # markets dashboard inverts that: the regime is the headline, and
    # repression is ONE regime among eight it can name.
    #
    # Tab order now follows the decision sequence a reader actually needs:
    #   Regime (what environment)  ->  Portfolio (what to hold)
    #   ->  Growth / Credit-Rates (the axes behind the call)
    #   ->  Repression Watch (the original thesis, now a sub-state)
    #   ->  reference tabs.
    (tab7, tab_port, tab_alpha, tab_cvx, tab_growth, tab_curve, tab1, tab2,
     tab3, tab4, tab5, tab6, tab_logs) = st.tabs(
        ["🌡️ Regime Classifier", "🧭 Portfolio Construction",
         "⚡ Return Engine", "🛡️ Convexity Sleeve", "📉 Growth Monitor",
         "📐 Yield Curve", "📋 Repression Watch", "📈 Historical Charts",
         "⏱ Catalyst Timeline", "👁 Daily Watchlist", "💰 Regime Playbooks",
         "🏦 Fed Balance Sheet (H.4.1)", "📋 Daily & Weekly Logs"]
    )

    # ── TAB 7: REGIME CLASSIFIER ──────────────────────────────────────────────
    # MANUAL MACRO FLAGS — this call site had NEVER received these, on either
    # pair. Two separate gaps closed here at once:
    #
    #   fed_bs_expanding / deficit_gt_5pct_gdp
    #       Added to Portfolio-Tracker's checklist_tab.py months ago but never
    #       propagated to this repo's own call site. Consequence: both flags
    #       sat permanently in repression_score()'s missing[] list here, and
    #       the live score was structurally capped below its true value on
    #       THIS dashboard specifically, even after the fix shipped elsewhere.
    #
    #   cape / top20_concentration_pct
    #       New. Arms the goldilocks valuation/concentration guard. Without
    #       these, the guard fails open (by design) and reports "not
    #       supplied — not evaluated" — which is exactly what surfaced this
    #       gap. Not hypothetical: CAPE was 42 as of 2026-08-10, above the
    #       guard's own 40.0 block level, while goldilocks was firing here
    #       unguarded.
    #
    # v4, Sept 2026: the four flags now come from macro_flags.py (shared, all
    # three repos) — Fed balance sheet from live WALCL, top-20 concentration
    # from SPY's daily holdings, CAPE from multpl, deficit manual-and-dated.
    # Each live input falls back to a DATED manual value and says so below
    # the regime card. They used to be hand-typed here (CAPE 42.0 from
    # 2026-08-10), and the valuation guard that sets the current regime label
    # was running on that number with nothing on screen showing its age.
    import macro_flags as _mflags

    # Adapter bridges this app's 2-arg _fetch_fred_inline(series_id, start_date)
    # to the classifier's expected fetch_fred(series_id, api_key, start_date).
    with tab7:
        def _fred_adapter(series_id, api_key, start_date="2015-01-01"):
            return _fetch_fred_inline(series_id, start_date)
        _flags = _mflags.get_flags(fetch_fred=_fred_adapter, api_key=fred_key)
        _regime_out = render_regime_section(
            fred_key, fetch_fred=_fred_adapter,
            **_mflags.classifier_kwargs(_flags),
            vix=_live_vix(), vix_pct_rank=_live_vix_rank(),
        )
        with st.expander("🧾 Regime inputs the classifier can't fetch itself — source and age",
                         expanded=bool(_flags["warnings"])):
            for _line in _mflags.summary_lines(_flags):
                st.markdown(f"- {_line}")
            for _w in _flags["warnings"]:
                st.warning(_w)
            st.caption("Manual values live in macro_flags.MANUAL (update value AND asof together). "
                       "CAPE and concentration arm the goldilocks valuation guard; the Fed and "
                       "deficit flags feed the repression score.")

        # ── FOUR-QUADRANT MACRO MAP ─────────────────────────────────────────
        # Rendered ABOVE the 9-regime detail because it answers the prior
        # question: "what macro environment is this?" -- the universal map
        # (growth x inflation) every allocator knows, and specifically the
        # intellectual foundation of the All-Weather portfolio itself.
        # The regime classifier then answers "what SPECIFICALLY is happening
        # inside that box right now." Both are needed; neither replaces the
        # other. Fetches NOTHING -- pure synthesis of the growth composite
        # and CPI that _regime_out already carries.
        try:
            import macro_quadrant as _mq
            _sig = (_regime_out or {}).get("signals")
            _q = _mq.classify(
                growth=(_regime_out or {}).get("growth"),
                cpi_yoy=getattr(_sig, "cpi_yoy", None),
                cpi_3m_saar=getattr(_sig, "cpi_3m_saar", None),
                breakeven_10y=getattr(_sig, "breakeven_10y", None),
                regime_key=((_regime_out or {}).get("regime") or {}).get("key"),
                cpi_mom_sa=getattr(_sig, "cpi_mom_sa", None))
            # Cross-check the composite nowcast against realised GDP + GDPNow.
            # The composite is the AXIS INPUT (real-time); GDP is the ANCHOR
            # (authoritative but quarterly, lagged and revised). A persistent
            # disagreement means the proxy has stopped tracking -- or is
            # catching a turn GDP has not registered yet.
            _gdp = _mq.gdp_anchor(fetch_fred=_fred_adapter, api_key=fred_key,
                                  composite_direction=_q["growth_axis"]["direction"],
                                  growth=(_regime_out or {}).get("growth"))
            # Persist today's reading (idempotent per day) so future sessions
            # can see whether a disagreement is new or has persisted across
            # multiple readings -- the one thing a single manual check can't
            # see at all. Never blocks rendering if the write fails.
            _mq.record_reading(composite_direction=_q["growth_axis"]["direction"],
                               composite_score=_q["growth_axis"].get("score"),
                               gdp=_gdp)
            _persist = _mq.check_persistence()
            _mq.render(st, _q, gdp=_gdp, persistence=_persist)
            st.markdown("---")
            st.caption("**Below: the 9-regime classifier** — what specifically is "
                       "happening inside that box, and the actual weight tilts.")
        except Exception as _e:
            st.caption(f"⚠ Macro quadrant unavailable: {_e}")

    # Publish this dashboard's outputs so All-Weather can consume them.
    # Mirrors rotation_bridge's pattern — same storage backend, same
    # staleness discipline. Failure here must never break the dashboard.
    try:
        import markets_bridge as _mb
        if _regime_out:
            _mb.publish(
                regime=_regime_out.get("regime", {}),
                repression=_regime_out.get("repression", {}),
                growth=_regime_out.get("growth"),
                kmlm=_regime_out.get("kmlm"),
                targets=_regime_out.get("targets"),
                notes="auto-published on Markets Dashboard render")
    except Exception as _e:
        print(f"[markets_bridge] publish skipped: {_e}")

    # ── TAB: PORTFOLIO CONSTRUCTION ───────────────────────────────────────────
    with tab_port:
        try:
            import portfolio_construction as pc
            import regime_classifier as _rc
            if _regime_out:
                _reg = _regime_out.get("regime", {})
                _wts = _regime_out.get("targets", {})
                _growth = _regime_out.get("growth")
                _cvx = None
                try:
                    import risk_budget as _rb_mod
                    _vq = _rb_mod.vol_quartile(_live_vix(), None)
                    _cvx = _rb_mod.convexity_budget(_vq, _reg.get("key", ""))["pct_of_nav"]
                except Exception:
                    pass
                _plan = pc.build(_reg.get("key", "neutral"), _wts,
                                 _rc.BASE_WEIGHTS, growth=_growth,
                                 convexity_pct=_cvx)
                pc.render(st, _plan, _rc.BASE_WEIGHTS)
            else:
                st.info("Run the Regime Classifier tab first — this view is "
                       "built from its output.")
        except Exception as e:
            st.error(f"Portfolio construction unavailable: {e}")

    # ── TAB: RETURN ENGINE ────────────────────────────────────────────────────
    # The four return-oriented layers. Everything else in this dashboard is a
    # RISK framework — it answers "what environment is this and how do I avoid
    # being badly wrong". These four answer "given that, how do I size to be
    # right". They do not manufacture returns; they improve the quality of
    # exposure, concentration and timing decisions.
    with tab_alpha:
        st.markdown("## Return Engine")
        st.caption(
            "Relative strength · trend gating · conviction sizing · factor "
            "exposure. These layers improve decision QUALITY — they do not "
            "create returns from nothing. Realistic contribution is a few "
            "points of annualised return over a full cycle, mostly by "
            "avoiding drawdowns rather than capturing extra upside."
        )

        try:
            import regime_classifier as _rc
            import relative_strength as _rs_mod
            import trend_filter as _tf
            import position_sizing as _ps
            import factor_exposure as _fx

            _universe = list(_rc.BASE_WEIGHTS.keys())
            _fp = _rc._inline_fetch_prices

            _sub = st.radio(
                "Layer", ["Relative Strength", "Trend Filter",
                          "Position Sizing", "Factor Exposure"],
                horizontal=True, label_visibility="collapsed")

            if _sub == "Relative Strength":
                with st.spinner("Ranking universe…"):
                    _rs = _rs_mod.rank_universe(_fp, _universe)
                _rs_mod.render(st, _rs, _rc.BASE_WEIGHTS)

            elif _sub == "Trend Filter":
                with st.spinner("Assessing trends…"):
                    _tr = _tf.assess_universe(_fp, _universe)
                _tf.render(st, _tr, _rc.BASE_WEIGHTS)

            elif _sub == "Position Sizing":
                with st.spinner("Scoring conviction…"):
                    _rs = _rs_mod.rank_universe(_fp, _universe)
                    _tr = _tf.assess_universe(_fp, _universe)
                _reg_key = (_regime_out or {}).get("regime", {}).get("key", "")
                # A CONFIRMED regime is any state the classifier positively
                # named -- including term_premium_repricing and growth_scare,
                # which are as definite a read as goldilocks. Only the
                # transition/neutral states are genuinely unconfirmed. Missing
                # a regime here silently caps conviction scoring at 2/3.
                _confirmed = _reg_key in ("goldilocks", "inflationary_repression",
                                          "hard_repression", "stagflation",
                                          "term_premium_repricing",
                                          "restrictive_tightening", "credit_stress",
                                          "growth_scare", "liquidity_crisis")
                _conv = {}
                for tk in _universe:
                    _conv[tk] = _ps.score_conviction(
                        regime_confirmed=_confirmed,
                        rs_quartile=_rs.get("quartiles", {}).get(tk),
                        trend_state=_tr.get("states", {}).get(tk, {}).get("state"),
                        valuation_cheap=None)

                st.markdown("##### Leverage controls")
                _lev_on = st.checkbox(
                    "Enable leverage (default OFF)", value=False,
                    help="Leverage is OFF by default. Every gate below must "
                         "pass; any single failure returns 1.00x.")
                _corr = st.number_input(
                    "Average pairwise correlation", 0.0, 1.0, 0.60, 0.05,
                    help="From the Factor Exposure layer. Above 0.55 leverage "
                         "is refused — this is the 2022 risk-parity failure "
                         "mode.")
                _rvol = st.number_input(
                    "Realised portfolio vol (annualised %)", 0.0, 60.0,
                    14.0, 0.5)
                _avg_conv = (sum(c["multiplier"] for c in _conv.values())
                             / max(len(_conv), 1))
                _lev = _ps.leverage_decision(
                    enabled=_lev_on, regime_key=_reg_key,
                    avg_correlation=_corr, realised_vol=_rvol,
                    conviction_avg=_avg_conv)
                _ps.render(st, _conv, _lev, _rc.BASE_WEIGHTS)

            else:
                with st.spinner("Decomposing factor exposure…"):
                    _res = _fx.analyse(_fp, _rc.BASE_WEIGHTS)
                _fx.render(st, _res)

        except Exception as e:
            st.error(f"Return Engine unavailable: {e}")

    # ── TAB: CONVEXITY SLEEVE ─────────────────────────────────────────────────
    with tab_cvx:
        try:
            import convexity_sleeve as cvx
            import risk_budget as rb_mod

            _vix = _live_vix()
            _rank = _live_vix_rank()

            st.caption(
                "⚠ Educational/analytical tool, not a recommendation. Options "
                "carry TOTAL LOSS OF PREMIUM as the base case here — most "
                "quarters this expires worthless by design. Premium figures "
                "are Black-Scholes estimates, not quotes."
            )

            cc1, cc2, cc3 = st.columns(3)
            _nav = cc1.number_input("Portfolio NAV ($)", min_value=10_000,
                                    max_value=100_000_000, value=100_000,
                                    step=10_000)
            _spx = cc2.number_input("S&P 500 index level", min_value=1000.0,
                                    max_value=20_000.0, value=7745.0, step=5.0)
            _instr = cc3.selectbox("Structure",
                                   ["SPY put (outright)", "SPY put SPREAD",
                                    "SPX put (outright)"])

            # Build the vol-priced budget from the SAME logic risk_budget uses
            # for the whole framework — this tab does not invent its own
            # sizing rule.
            _vq = {"available": False, "quartile": None,
                   "detail": "VIX percentile unavailable."}
            if _vix is not None and _rank is not None:
                _q = (1 if _rank < 25 else 2 if _rank < 50
                      else 3 if _rank < 75 else 4)
                _vq = {"available": True, "quartile": _q, "pct_rank": _rank,
                       "detail": (f"VIX {_vix:.1f} is the {_rank:.0f}th "
                                 f"percentile of its trailing year → Q{_q}")}
            _budget = rb_mod.convexity_budget(_vq, "", nav=_nav)

            _plan = cvx.design(
                nav=_nav, budget_pct=_budget["pct_of_nav"], spot=_spx,
                vix=_vix,
                use_spx=(_instr == "SPX put (outright)"),
                use_spread=(_instr == "SPY put SPREAD"))
            cvx.render(st, _plan, _budget, _nav)
        except Exception as e:
            st.error(f"Convexity sleeve unavailable: {e}")

    # ── TAB: YIELD CURVE ──────────────────────────────────────────────────────
    with tab_curve:
        try:
            import curve_analysis as ca
            _cv = ca.assess(_fred_adapter, fred_key)
            ca.render(st, _cv)
        except Exception as e:
            st.error(f"Curve analysis unavailable: {e}")

    # ── TAB: GROWTH MONITOR ───────────────────────────────────────────────────
    with tab_growth:
        st.markdown("### Growth Monitor")
        st.caption(
            "The fourth macro axis. This framework was built around rates, "
            "credit and valuation — growth was absent entirely, which is why "
            "a contracting economy could not be named as a regime until now. "
            "Two labour series and two consumer series, each voting "
            "independently."
        )
        try:
            import growth_signals as gs
            _g = gs.assess(_fred_adapter, fred_key)
            _gcol = {"CONTRACTING": "#dc2626", "DETERIORATING": "#d97706",
                     "NEUTRAL": "#6b7280", "EXPANDING": "#16a34a"}.get(
                         _g.get("state"), "#6b7280")
            st.markdown(
                f"<h2 style='color:{_gcol};margin:8px 0;'>{_g.get('state')} "
                f"<span style='font-size:1rem;color:#9ca3af;'>"
                f"({_g.get('score', 0):+d})</span></h2>",
                unsafe_allow_html=True)
            st.caption(_g.get("detail", ""))
            if not _g.get("confirmed"):
                st.warning("⚠ UNCONFIRMED — fewer than 3 of 4 series are "
                          "live, so the classifier will NOT act on this "
                          "reading. A single noisy series must never move a "
                          "regime on its own.")
            st.markdown("---")
            for v in _g.get("votes", []):
                icon = "🔴" if v["vote"] < 0 else "🟢" if v["vote"] > 0 else "⚪"
                st.markdown(f"### {icon} {v['name']}")
                st.markdown(f"**{v['reading']}** &nbsp; (vote {v['vote']:+d})")
                st.caption(v["detail"])
                st.markdown("")
            if _g.get("missing"):
                st.info(f"Missing series: {', '.join(_g['missing'])}. These "
                       f"cast NO vote — a missing input and a neutral input "
                       f"are different states, and this panel will never "
                       f"conflate them.")
        except Exception as e:
            st.error(f"Growth monitor unavailable: {e}")

    # ── TAB 1: SCORECARD ──────────────────────────────────────────────────────
    with tab1:
        st.markdown('<p class="sec-label">Indicator-by-indicator scorecard</p>',
                    unsafe_allow_html=True)

        for ind in indicators:
            status  = ind["status"]
            bar_pct = min(ind["bar_pct"], 100)
            bar_clr = color_hex(status)

            st.markdown(
                f'<div class="ind-card {status}">'
                f'<div style="display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:8px;margin-bottom:10px;">'
                f'  <div>'
                f'    <div class="ind-name">{status_icon(status)} {ind["name"]}</div>'
                f'    <div class="ind-sub">{ind["sub"]}</div>'
                f'  </div>'
                f'  {badge_html(ind["reading"], status)}'
                f'</div>'
                # progress bar
                f'<div style="display:flex;justify-content:space-between;font-size:.7rem;color:#5c6475;font-family:monospace;margin-bottom:5px;">'
                f'  <span>{ind["bar_left"]}</span><span>{ind["bar_right"]}</span>'
                f'</div>'
                f'<div style="height:6px;background:#1a1e25;border-radius:3px;overflow:hidden;border:1px solid #242830;">'
                f'  <div style="height:100%;width:{bar_pct}%;background:linear-gradient(90deg,{bar_clr}88,{bar_clr});border-radius:3px;"></div>'
                f'</div>'
                f'<div class="ind-note">{ind["note"]}</div>'
                f'</div>',
                unsafe_allow_html=True
            )

    # ── TAB 2: HISTORICAL CHARTS ───────────────────────────────────────────────
    with tab2:
        st.markdown('<p class="sec-label">Historical data — last 5 years</p>',
                    unsafe_allow_html=True)

        # ── SPY vs Treasury Yield Overlay ──────────────────────────────────────
        st.markdown("### SPY vs 2, 10 & 30-Year Treasury Yields")

        # Inline fallback: fetch any missing yield series on the spot
        for yf_ticker, raw_key, series_key, divisor in [
            ("^IRX", "treasury_2y",  "treasury_2y_series",  10.0),
            ("^TYX", "treasury_30y", "treasury_30y_series", 1.0),
            ("SPY",  "spy_latest",   "spy_series",          1.0),
        ]:
            if raw.get(series_key) is None or len(raw.get(series_key, pd.Series(dtype=float))) == 0:
                with st.spinner(f"Loading {yf_ticker}…"):
                    s = fetch_yf_series(yf_ticker, period="5y")
                    if len(s) > 0 and divisor != 1.0:
                        s = s / divisor
                    raw[series_key] = s
                    raw[raw_key]    = latest(s)
                    if "indicator_data" in st.session_state:
                        st.session_state["indicator_data"][series_key] = s
                        st.session_state["indicator_data"][raw_key]    = latest(s)
                    # Recompute SPY earnings yield if SPY just loaded
                    if yf_ticker == "SPY" and len(s) > 0:
                        ey = (230.0 / s) * 100
                        raw["spy_earnings_yield_series"] = ey
                        raw["spy_earnings_yield"]        = latest(ey)

        st.markdown(
            "<span style='color:#9aa3b2;font-size:.82rem;'>"
            "Overlays SPY price (right axis) with 2-yr, 10-yr, and 30-yr Treasury yields (left axis). "
            "When Treasury yields rise above the SPY earnings yield (~"
            f"{raw.get('spy_earnings_yield') or 0:.1f}% today"
            "), bonds compete with equities for capital — a key repression signal."
            "</span>",
            unsafe_allow_html=True
        )

        # Controls row
        ctrl1, ctrl2, ctrl3 = st.columns([2, 2, 3])
        with ctrl1:
            show_spy_price = st.toggle("Show SPY price", value=True, key="tog_spy")
        with ctrl2:
            show_earnings_yield = st.toggle("Show SPY earnings yield", value=True,
                                             key="tog_ey")
        with ctrl3:
            chart_period = st.select_slider(
                "Period", options=["1Y", "2Y", "3Y", "5Y"], value="5Y",
                key="chart_period"
            )

        period_days = {"1Y": 252, "2Y": 504, "3Y": 756, "5Y": 1260}[chart_period]

        # Build overlay figure
        fig_overlay = go.Figure()

        # ── Bond yield traces (left y-axis) ────────────────────────────────────
        bond_series = [
            ("treasury_2y_series",  "2-yr Treasury",  "#4a8fd4", "dash"),
            ("treasury_10y_series", "10-yr Treasury", "#d4913a", "solid"),
            ("treasury_30y_series", "30-yr Treasury", "#e05252", "dot"),
        ]
        for key_name, label, color, dash in bond_series:
            s = raw.get(key_name, pd.Series(dtype=float))
            if s is not None and len(s) > 0:
                s_trim = s.dropna().tail(period_days)
                fig_overlay.add_trace(go.Scatter(
                    x=s_trim.index, y=s_trim.values,
                    name=label,
                    line=dict(color=color, width=2, dash=dash),
                    yaxis="y1",
                    hovertemplate=f"{label}: %{{y:.2f}}%<extra></extra>",
                ))

        # ── SPY earnings yield (left y-axis, same scale as bond yields) ────────
        if show_earnings_yield:
            ey = raw.get("spy_earnings_yield_series", pd.Series(dtype=float))
            if ey is not None and len(ey) > 0:
                ey_trim = ey.dropna().tail(period_days)
                fig_overlay.add_trace(go.Scatter(
                    x=ey_trim.index, y=ey_trim.values,
                    name="SPY Earnings Yield (EPS/Price)",
                    line=dict(color="#5a9e47", width=1.8, dash="dashdot"),
                    yaxis="y1",
                    hovertemplate="SPY Earnings Yield: %{y:.2f}%<extra></extra>",
                ))

        # ── SPY price (right y-axis) ────────────────────────────────────────────
        if show_spy_price:
            spy_s = raw.get("spy_series", pd.Series(dtype=float))
            if spy_s is not None and len(spy_s) > 0:
                spy_trim = spy_s.dropna().tail(period_days)
                fig_overlay.add_trace(go.Scatter(
                    x=spy_trim.index, y=spy_trim.values,
                    name="SPY Price ($)",
                    line=dict(color="rgba(255,255,255,0.25)", width=1.5),
                    fill="tozeroy",
                    fillcolor="rgba(255,255,255,0.04)",
                    yaxis="y2",
                    hovertemplate="SPY: $%{y:.2f}<extra></extra>",
                ))

        # ── Layout with dual axes ───────────────────────────────────────────────
        # Compute y-ranges for both axes
        bond_vals = []
        for key_name, _, _, _ in bond_series:
            s = raw.get(key_name, pd.Series(dtype=float))
            if s is not None and len(s) > 0:
                bond_vals.extend(s.dropna().tail(period_days).values.tolist())
        if show_earnings_yield:
            ey = raw.get("spy_earnings_yield_series", pd.Series(dtype=float))
            if ey is not None and len(ey) > 0:
                bond_vals.extend(ey.dropna().tail(period_days).values.tolist())

        y1_min = max(0, min(bond_vals) - 0.3) if bond_vals else 0
        y1_max = max(bond_vals) + 0.5 if bond_vals else 10

        spy_vals = []
        if show_spy_price:
            spy_s = raw.get("spy_series", pd.Series(dtype=float))
            if spy_s is not None and len(spy_s) > 0:
                spy_vals = spy_s.dropna().tail(period_days).values.tolist()
        y2_min = min(spy_vals) * 0.92 if spy_vals else 0
        y2_max = max(spy_vals) * 1.05 if spy_vals else 600

        fig_overlay.update_layout(
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            height=420,
            margin=dict(t=10, b=50, l=55, r=65),
            hovermode="x unified",
            legend=dict(
                orientation="h", yanchor="bottom", y=1.01,
                xanchor="left", x=0,
                font=dict(color="#9aa3b2", size=11),
                bgcolor="rgba(0,0,0,0)",
            ),
            xaxis=dict(
                showgrid=False,
                tickfont=dict(color="#5c6475", size=10),
                linecolor="#242830",
            ),
            yaxis=dict(
                title="Yield (%)",
                title_font=dict(color="#9aa3b2", size=11),
                tickfont=dict(color="#9aa3b2", size=10),
                gridcolor="#1a1e25",
                linecolor="#242830",
                range=[y1_min, y1_max],
                ticksuffix="%",
                side="left",
            ),
            yaxis2=dict(
                title="SPY Price ($)",
                title_font=dict(color="#5c6475", size=11),
                tickfont=dict(color="#5c6475", size=10),
                gridcolor="rgba(0,0,0,0)",
                linecolor="#242830",
                range=[y2_min, y2_max],
                tickprefix="$",
                side="right",
                overlaying="y",
                showgrid=False,
            ),
        )

        st.plotly_chart(fig_overlay, use_container_width=True,
                        config={"displayModeBar": True,
                                "modeBarButtonsToRemove": ["lasso2d", "select2d"]})

        # ── Current spread callouts ─────────────────────────────────────────────
        t2  = raw.get("treasury_2y")
        t10 = raw.get("treasury_10y")
        t30 = raw.get("treasury_30y")
        ey  = raw.get("spy_earnings_yield")
        spy_px = raw.get("spy_latest")

        m1, m2, m3, m4, m5 = st.columns(5)
        for col, label, val, color, suffix in [
            (m1, "2-yr Yield",       t2,  "#4a8fd4", "%"),
            (m2, "10-yr Yield",      t10, "#d4913a", "%"),
            (m3, "30-yr Yield",      t30, "#e05252", "%"),
            (m4, "SPY Earn. Yield",  ey,  "#5a9e47", "%"),
            (m5, "SPY Price",        spy_px, "#9aa3b2", ""),
        ]:
            val_str = (f"${val:,.2f}" if suffix == "" and val
                       else f"{val:.2f}{suffix}" if val else "N/A")
            col.markdown(
                f'<div style="background:#13161b;border:1px solid #242830;'
                f'border-radius:8px;padding:.65rem .85rem;text-align:center;">'
                f'<div style="font-size:1.1rem;font-weight:700;font-family:monospace;'
                f'color:{color};">{val_str}</div>'
                f'<div style="font-size:.68rem;color:#5c6475;text-transform:uppercase;'
                f'letter-spacing:.05em;margin-top:2px;">{label}</div>'
                f'</div>',
                unsafe_allow_html=True
            )

        # Yield curve shape callout
        if t2 and t10:
            spread_2_10 = round(t10 - t2, 2)
            curve_color = "#5a9e47" if spread_2_10 > 0 else "#e05252"
            curve_label = "Normal (upward sloping)" if spread_2_10 > 0.3 else \
                          "Flat" if spread_2_10 >= 0 else "INVERTED ⚠"
            st.markdown(
                f'<div style="margin-top:10px;font-size:.8rem;color:#9aa3b2;">'
                f'2s10s spread: <b style="color:{curve_color};">'
                f'{spread_2_10:+.2f}%</b> — Yield curve: '
                f'<b style="color:{curve_color};">{curve_label}</b>'
                f'</div>',
                unsafe_allow_html=True
            )

        st.markdown("---")

        # ── Individual macro charts (existing) ─────────────────────────────────
        st.markdown("**Individual macro indicator charts**")

        series_map = {
            "10-yr TIPS Real Yield (%)":    ("tips_real_yield_series",   0.0,  "Repression threshold: 0%",  "#4a8fd4"),
            "10-yr Treasury Nominal Yield":  ("treasury_10y_series",      5.0,  "Stress threshold: 5%",      "#d4913a"),
            "10-yr Breakeven Inflation (%)": ("breakeven_series",         3.0,  "Alert: 3%",                 "#5a9e47"),
            "Real Policy Rate (%)":          ("real_policy_rate_series",  0.0,  "Repression threshold: 0%",  "#e05252"),
            "HY Credit Spread (OAS %)":      ("hy_spread_series",         6.0,  "Alert threshold: 6%",       "#c76bdb"),
            "KRE Regional Bank ETF ($)":     ("kre_series",               None, "",                          "#4a8fd4"),
        }

        chart_cols = st.columns(2)
        for i, (title, (key, threshold, t_label, clr)) in enumerate(series_map.items()):
            series = raw.get(key)
            with chart_cols[i % 2]:
                st.markdown(f"**{title}**")
                if series is not None and len(series) > 0:
                    if threshold is not None:
                        fig = make_history_chart(series, title, threshold, t_label, clr)
                    else:
                        kre_52w = raw.get("kre_52w_high")
                        kre_threshold = round(kre_52w * 0.70, 2) if kre_52w else None
                        kre_label = f"−30% alert (${kre_threshold:.2f})" if kre_threshold else ""
                        fig = make_history_chart(
                            series, title, kre_threshold, kre_label, clr, fill=True
                        )
                    st.plotly_chart(fig, use_container_width=True,
                                    config={"displayModeBar": False})
                else:
                    st.markdown(
                        '<div style="background:#13161b;border:1px solid #242830;border-radius:10px;'
                        'padding:2rem;text-align:center;color:#5c6475;font-size:.8rem;">'
                        'Data unavailable — check FRED connection</div>',
                        unsafe_allow_html=True
                    )

        st.markdown("---")

        # ── Yield Curve & Credit Conditions ─────────────────────────────────────
        yield_curve_credit_section(raw)

        st.markdown("---")

        # ── Dollar, Debt & Gold Confirmation ────────────────────────────────────
        dollar_debt_gold_section(raw)

        st.markdown("---")

        # ── ACM Term Premium (manual upload) ────────────────────────────────────
        term_premium_section()

    # ── TAB 3: CATALYST TIMELINE ───────────────────────────────────────────────
    with tab3:
        st.markdown('<p class="sec-label">Key catalysts — what to watch and when</p>',
                    unsafe_allow_html=True)

        # v3: fired catalysts are demoted rather than left advertising
        # themselves. The Fed-chair entry rendered at urgency "high" with
        # "watch confirmation hearings closely" three months after Warsh took
        # office — and it resolved hawkish, the opposite of what it warned of.
        try:
            from indicators import split_catalysts
            pending, resolved = split_catalysts()
        except Exception:
            pending, resolved = list(CATALYSTS), []

        def _tl_item(cat, muted=False):
            dot_class = ("tl-dot-a" if muted else
                         "tl-dot-r" if cat["urgency"] == "high" else "tl-dot-a")
            symbol = "\u2713" if muted else ("!" if cat["urgency"] == "high" else "~")
            body = cat.get("resolution") or cat["desc"]
            st.markdown(
                f'<div class="tl-item" style="{"opacity:.6;" if muted else ""}">'
                f'<div class="{dot_class}">{symbol}</div>'
                f'<div>'
                f'  <div class="tl-title">{cat["title"]}</div>'
                f'  <div class="tl-desc">{body}</div>'
                f'</div>'
                f'</div>',
                unsafe_allow_html=True
            )
            st.markdown(
                '<div style="height:1px;background:#242830;margin:0 0 0 34px;"></div>',
                unsafe_allow_html=True
            )

        if not pending:
            st.info("No pending catalysts on the timeline. Add forward-dated "
                    "entries to CATALYSTS in indicators.py.")
        for cat in pending:
            _tl_item(cat)

        if resolved:
            with st.expander(f"\u2713 Resolved catalysts ({len(resolved)}) — "
                             f"what actually happened", expanded=False):
                st.caption("These fired. Their outcome is shown instead of the "
                           "original watch-instructions, so a resolved event "
                           "cannot keep presenting itself as pending.")
                for cat in resolved:
                    _tl_item(cat, muted=True)

    # ── TAB 4: DAILY WATCHLIST ─────────────────────────────────────────────────
    with tab4:
        st.markdown('<p class="sec-label">Daily / weekly watchlist</p>',
                    unsafe_allow_html=True)

        w_cols = st.columns(3)
        _live_watchlist = build_watchlist(raw)
        for i, w in enumerate(_live_watchlist):
            status_clr = {"safe": "#5a9e47", "warn": "#d4913a", "alert": "#e05252"}[w["status_class"]]
            badge_cls  = {"safe": "badge-green", "warn": "badge-amber", "alert": "badge-red"}[w["status_class"]]
            with w_cols[i % 3]:
                st.markdown(
                    f'<div class="watch-card">'
                    f'<div class="watch-title">{w["title"]}</div>'
                    f'<div class="watch-freq">{w["freq"]}</div>'
                    f'<div class="watch-desc">{w["desc"]}</div>'
                    f'<span class="badge {badge_cls}">{w["status"]}</span>'
                    f'</div><br>',
                    unsafe_allow_html=True
                )

    # ── TAB 5: WEALTH-BUILDING ASSETS ─────────────────────────────────────────
    with tab5:
        wealth_assets_tab(raw)

    # ── TAB 6: FED BALANCE SHEET ───────────────────────────────────────────────
    with tab6:
        fed_balance_sheet_tab(raw)


    # ── TAB: DAILY & WEEKLY LOGS ──────────────────────────────────────────────
    # Same log_viewer used by All-Weather, reading this repo's own logs/
    # directory. Placed INSIDE main(), immediately after tab6 — same
    # indentation and scope as every other real tab, so tab_logs (a name
    # local to main()) is actually in scope when this block runs. The
    # previous version was appended to the raw end of the file, OUTSIDE
    # main() and after the router that calls it — tab_logs had already gone
    # out of scope by the time that code ran, which is exactly what produced
    # the NameError.
    with tab_logs:
        try:
            import log_viewer
            log_viewer.render(st)
        except Exception as e:
            st.error(f"Log viewer unavailable: {e}")
            st.caption("Reports are still written to logs/summaries/ in the "
                      "repo regardless of this tab.")

    # ── Footer ────────────────────────────────────────────────────────────────
    st.markdown("---")
    st.markdown(
        "<div style='font-size:.72rem;color:#5c6475;line-height:1.6;'>"
        "<b>Sources:</b> IMF World Economic Outlook · CBO Budget &amp; Economic Outlook · "
        "FRED (Federal Reserve Bank of St. Louis) · Yahoo Finance · "
        "ICE BofA Bond Indices (via FRED) · NY Fed ACM Term Premium Model (manual upload).<br>"
        "<b>Disclaimer:</b> Educational research only — not investment advice. "
        "Past performance does not guarantee future results."
        "</div>",
        unsafe_allow_html=True
    )


# ─────────────────────────────────────────────────────────────────────────────
#  FED BALANCE SHEET (H.4.1) TAB
# ─────────────────────────────────────────────────────────────────────────────

def fed_balance_sheet_tab(raw: dict):
    """
    Renders the Fed H.4.1 Balance Sheet weekly tracker tab.
    Data sourced from FRED — updated every Thursday at 4:30 PM ET.
    """

    st.markdown("""
    <style>
      .bs-kpi {
        background: #13161b; border: 1px solid #242830; border-radius: 10px;
        padding: .9rem 1rem; text-align: center;
      }
      .bs-kpi-val   { font-size: 1.55rem; font-weight: 700; font-family: monospace; }
      .bs-kpi-label { font-size: .7rem; text-transform: uppercase; letter-spacing: .06em;
                      color: #5c6475; margin-top: 3px; }
      .bs-kpi-sub   { font-size: .72rem; color: #5c6475; margin-top: 2px; }

      .bs-card {
        background: #13161b; border: 1px solid #242830; border-radius: 10px;
        padding: 1rem 1.1rem; margin-bottom: 10px; border-left: 3px solid;
      }
      .bs-card-title { font-size: .92rem; font-weight: 600; color: #e8eaf0; margin-bottom: 3px; }
      .bs-card-val   { font-size: 1.3rem; font-weight: 700; font-family: monospace; margin-bottom: 4px; }
      .bs-card-sub   { font-size: .75rem; color: #9aa3b2; line-height: 1.5; margin-bottom: 6px; }
      .bs-card-why   { font-size: .78rem; color: #5c6475; line-height: 1.5; border-top: 1px solid #1a1e25;
                       padding-top: 7px; margin-top: 4px; }

      .timeline-entry {
        display: flex; gap: 12px; padding-bottom: 14px; position: relative;
      }
      .timeline-entry:not(:last-child)::before {
        content: ''; position: absolute; left: 10px; top: 22px; bottom: 0;
        width: 1px; background: #242830;
      }
      .tl-dot-bs {
        width: 21px; height: 21px; border-radius: 50%; flex-shrink: 0;
        display: flex; align-items: center; justify-content: center;
        font-size: 9px; font-weight: 700; margin-top: 1px;
      }
    </style>
    """, unsafe_allow_html=True)

    # ── Header ─────────────────────────────────────────────────────────────────
    st.markdown('<p class="sec-label">Federal Reserve H.4.1 · Balance Sheet Weekly Tracker</p>',
                unsafe_allow_html=True)

    import datetime as dt
    today      = dt.date.today()
    last_thurs = today - dt.timedelta(days=(today.weekday() - 3) % 7)
    next_thurs = last_thurs + dt.timedelta(days=7)

    st.markdown(
        f"<span style='color:#9aa3b2;font-size:.85rem;'>"
        f"Released every Thursday at 4:30 PM ET · "
        f"Last release: <b style='color:#e8eaf0;'>{last_thurs.strftime('%B %d, %Y')}</b> · "
        f"Next release: <b style='color:#e8eaf0;'>{next_thurs.strftime('%B %d, %Y')}</b>"
        f"</span>",
        unsafe_allow_html=True
    )
    st.markdown(
        "<span style='font-size:.78rem;color:#5c6475;'>"
        "Source: FRED — WALCL, TREAST, WSHOMCB, WTREGEN, WRESBAL, RRPONTSYD · "
        "<a href='https://www.federalreserve.gov/releases/h41/current/' "
        "style='color:#4a8fd4;'>View latest H.4.1 release →</a>"
        "</span>",
        unsafe_allow_html=True
    )
    st.markdown("<br>", unsafe_allow_html=True)

    # ── FRED fetch status ─────────────────────────────────────────────────────
    fetch_status = raw.get("bs_fetch_status", {})
    BS_SERIES = ["WALCL", "TREAST", "WSHOMCB", "WTREGEN", "WRESBAL", "RRPONTSYD"]

    loaded_bs  = [s for s in BS_SERIES if fetch_status.get(s, 0) > 0]
    missing_bs = [s for s in BS_SERIES if fetch_status.get(s, 0) == 0]

    # ── If no H.4.1 data at all, attempt inline fetch on the spot ─────────────
    if not fetch_status or len(loaded_bs) == 0:
        st.info("⏳ Fetching H.4.1 balance sheet data from FRED…")
        fred_key = _resolve_fred_key()

        def _bs_inline(series_id, divisor):
            s = fetch_fred(series_id, fred_key, "2019-01-01")
            return (s / divisor) if len(s) > 0 else pd.Series(dtype=float)

        walcl_s   = _bs_inline("WALCL",     1e6)
        treast_s  = _bs_inline("TREAST",    1e6)
        mbs_s     = _bs_inline("WSHOMCB",   1e6)
        tga_s     = _bs_inline("WTREGEN",   1e3)
        resbal_s  = _bs_inline("WRESBAL",   1e3)
        rrp_s     = _bs_inline("RRPONTSYD", 1)

        # Patch into raw and session state so they persist for this session
        raw["bs_total_assets"]        = walcl_s
        raw["bs_total_assets_latest"] = latest(walcl_s)
        raw["bs_treasuries"]          = treast_s
        raw["bs_treasuries_latest"]   = latest(treast_s)
        raw["bs_mbs"]                 = mbs_s
        raw["bs_mbs_latest"]          = latest(mbs_s)
        raw["bs_tga"]                 = tga_s
        raw["bs_tga_latest"]          = latest(tga_s)
        raw["bs_reserves"]            = resbal_s
        raw["bs_reserves_latest"]     = latest(resbal_s)
        raw["bs_rrp"]                 = rrp_s
        raw["bs_rrp_latest"]          = latest(rrp_s)

        # 4-week trends for reserves and TGA -- same delta-over-4-weeks
        # pattern already used for WALCL's wk4 below, applied to the two
        # OTHER series the reserve-cushion tripwire needs.
        def _4wk_chg(series):
            sd = series.dropna()
            if len(sd) < 5:
                return None
            return round((sd.iloc[-1] - sd.iloc[-5]) / 4 * 1000, 1)

        raw["bs_reserves_4wk_bn"] = _4wk_chg(resbal_s)
        raw["bs_tga_4wk_bn"]      = _4wk_chg(tga_s)

        if len(walcl_s) >= 2:
            wc = walcl_s.dropna()
            raw["bs_wow_change_bn"] = round((wc.iloc[-1] - wc.iloc[-2]) * 1000, 1)
            # Multi-week rates for the posture classifier. Computed from the
            # SAME already-fetched series — no extra network calls.
            if len(wc) >= 5:
                raw["bs_4wk_avg_bn"] = round(
                    (wc.iloc[-1] - wc.iloc[-5]) / 4 * 1000, 1)
            if len(wc) >= 14:
                raw["bs_13wk_avg_bn"] = round(
                    (wc.iloc[-1] - wc.iloc[-14]) / 13 * 1000, 1)
            if len(wc) >= 53:
                raw["bs_52wk_change_bn"] = round(
                    (wc.iloc[-1] - wc.iloc[-53]) * 1000, 1)
        bs_peak_t = 8.965
        walcl_lv = latest(walcl_s)
        raw["bs_drawdown_pct"] = (
            round((bs_peak_t - walcl_lv) / bs_peak_t * 100, 1)
            if walcl_lv else None
        )
        fetch_status = {
            "WALCL":     len(walcl_s),
            "TREAST":    len(treast_s),
            "WSHOMCB":   len(mbs_s),
            "WTREGEN":   len(tga_s),
            "WRESBAL":   len(resbal_s),
            "RRPONTSYD": len(rrp_s),
        }
        raw["bs_fetch_status"] = fetch_status
        if "indicator_data" in st.session_state:
            st.session_state["indicator_data"] = raw

        loaded_bs  = [s for s in BS_SERIES if fetch_status.get(s, 0) > 0]
        missing_bs = [s for s in BS_SERIES if fetch_status.get(s, 0) == 0]


        if loaded_bs:
            st.success(f"✅ Fetched {len(loaded_bs)}/6 H.4.1 series successfully.")
        else:
            st.error(
                "❌ Could not fetch H.4.1 data from FRED. "
                "FRED may be temporarily unavailable or rate-limited. "
                "Try clicking **🔄 Refresh data** in a minute."
            )
            if st.button("🔄 Retry now", type="primary", key="bs_force_refresh"):
                for k in ["indicator_data", "indicator_ts"]:
                    st.session_state.pop(k, None)
                st.rerun()
            return

    elif missing_bs:
        with st.expander(f"⚠️ {len(missing_bs)} series failed: {', '.join(missing_bs)}",
                         expanded=False):
            st.markdown(
                f"**Loaded ({len(loaded_bs)}):** {', '.join(loaded_bs)}\n\n"
                f"**Failed ({len(missing_bs)}):** {', '.join(missing_bs)}\n\n"
                "Possible causes: FRED rate limit (120 req/min), temporary network block. "
                f"Row counts: {fetch_status}"
            )
            if st.button("🔄 Retry FRED fetch", key="bs_retry"):
                st.session_state.pop("indicator_data", None)
                st.session_state.pop("indicator_ts", None)
                st.rerun()
    else:
        st.success(
            f"✅ All 6 H.4.1 series loaded — "
            f"{', '.join(f'{s}: {fetch_status[s]}' for s in BS_SERIES)} rows",
            icon=None,
        )

    st.markdown("<br>", unsafe_allow_html=True)

    # ── Pull values ─────────────────────────────────────────────────────────────
    total_assets = raw.get("bs_total_assets_latest")   # trillions
    treasuries   = raw.get("bs_treasuries_latest")     # trillions
    mbs          = raw.get("bs_mbs_latest")            # trillions
    tga          = raw.get("bs_tga_latest")            # billions
    reserves     = raw.get("bs_reserves_latest")       # billions
    rrp          = raw.get("bs_rrp_latest")            # billions
    wow_change   = raw.get("bs_wow_change_bn")         # billions WoW change
    drawdown     = raw.get("bs_drawdown_pct")          # % from peak

    # ── Reserve cushion status + Money supply (M2) ──────────────────────────
    # v2 FIX: this used to live inside the `if not fetch_status...:` branch
    # above, which only executes on a COLD cache -- bs_fetch_status is only
    # ever written INSIDE that same branch, so the moment it's cached into
    # st.session_state, every later rerun takes the elif/else path instead
    # and this code silently never ran again for the rest of the session.
    # No error, nothing visibly broken -- it just stopped rendering, which is
    # exactly what "I don't see any rendering of the values" looks like from
    # the outside.
    #
    # Fix: moved to this CONVERGED point (reached regardless of which branch
    # populated the data above) and made fully self-contained -- its own
    # fetch, not dependent on locally-scoped variables (_bs_inline, resbal_s,
    # tga_s) that only exist inside the fallback branch's own scope.
    _rc_key = _resolve_fred_key()

    def _bs_fresh(series_id, divisor, start="2019-01-01"):
        try:
            s_ = fetch_fred(series_id, _rc_key, start)
            return (s_ / divisor) if s_ is not None and len(s_) > 0 else pd.Series(dtype=float)
        except Exception:
            return pd.Series(dtype=float)

    try:
        import tripwires as _tw
        _resbal_fresh = _bs_fresh("WRESBAL", 1e3)
        _tga_fresh = _bs_fresh("WTREGEN", 1e3)

        def _4wk(series):
            sd = series.dropna()
            return (round((sd.iloc[-1] - sd.iloc[-5]) / 4 * 1000, 1)
                    if len(sd) >= 5 else None)

        _rc = _tw.reserve_cushion(rrp, _4wk(_resbal_fresh), _4wk(_tga_fresh))
        if _rc is not None:
            _rc_colour = {"CRITICAL": "#e05252", "HIGH": "#d4913a",
                         "MEDIUM": "#5a9e47"}.get(_rc["severity"], "#5c6475")
            st.markdown(
                f'<div style="background:#13161b;border:1px solid #242830;'
                f'border-left:4px solid {_rc_colour};border-radius:10px;'
                f'padding:.85rem 1.25rem;margin:.6rem 0;">'
                f'<span style="font-size:.88rem;font-weight:700;'
                f'color:{_rc_colour};">Reserve cushion: {_rc["severity"]}'
                f'</span><br><span style="font-size:.78rem;color:#9aa3b2;">'
                f'{_rc["note"]}</span></div>', unsafe_allow_html=True)
        else:
            st.caption("Reserve cushion status unavailable — RRP level not "
                      "returned by FRED on this fetch.")
    except Exception as _e:
        st.caption(f"⚠ Reserve cushion status unavailable: {_e}")

    st.markdown("---")
    st.markdown("##### Money supply — context, not a signal")
    st.warning(
        "⚠ **For the direct, precise, weekly signal of Fed money "
        "printing, see Total Assets / Bank Reserves further down this "
        "page, not M1/M2 here.** QE is the Fed expanding its OWN balance "
        "sheet — those numbers ARE that expansion, weekly, unmixed with "
        "anything else. M1 and M2 below are downstream: monthly, and "
        "blended with fiscal policy and ordinary bank lending, which is "
        "exactly why M1 and M2 can tell visibly different stories about "
        "the same period — M1's faster, more liquid composition reacts "
        "more sharply than M2's stickier, savings-heavy mix, but neither "
        "is a cleaner read on Fed purchases specifically than the "
        "balance-sheet numbers themselves."
    )
    st.caption(
        "Every metric below is thematic backdrop on the same liquidity "
        "conditions the balance sheet and reserve cushion (further down "
        "this page) already track more directly. Deliberately NOT a "
        "classifier input and NOT a tripwire — same treatment already "
        "given to curve inversions and CAPE elsewhere in this framework. "
        "Full definitions and interpretation notes are in the expander "
        "at the bottom of this section — read those before treating any "
        "number here as decisive."
    )
    try:
        m1_s = _bs_fresh("M1SL", 1e3)
        m2_s = _bs_fresh("M2SL", 1e3)
        gdp_s = _bs_fresh("GDP", 1e3)          # nominal GDP, quarterly, SAAR
        cpi_s = _bs_fresh("CPIAUCNS", 1)       # NSA, per this framework's own
                                                # hard rule — never CPIAUCSL
                                                # for real-rate/real-growth math

        if len(m2_s) <= 13:
            st.caption("M2SL fetch returned insufficient history.")
        else:
            m2d, m1d = m2_s.dropna(), m1_s.dropna()
            m2_now = float(m2d.iloc[-1])
            m2_yoy = round((m2d.iloc[-1] / m2d.iloc[-13] - 1) * 100, 1)
            m2_3m_saar = (round(((m2d.iloc[-1] / m2d.iloc[-4]) ** 4 - 1) * 100, 1)
                         if len(m2d) >= 4 else None)
            m1_now = float(m1d.iloc[-1]) if len(m1d) else None

            # Real M2 growth = nominal M2 YoY minus CPI YoY (NSA). The
            # headline metric of this section — see the expander for why.
            cpi_yoy_local = None
            if len(cpi_s.dropna()) >= 13:
                cd = cpi_s.dropna()
                cpi_yoy_local = round((cd.iloc[-1] / cd.iloc[-13] - 1) * 100, 1)
            real_m2_yoy = (round(m2_yoy - cpi_yoy_local, 1)
                          if cpi_yoy_local is not None else None)

            # Velocity = nominal GDP (already annual-rate) / M2 stock.
            # GDP is quarterly and lags — its own "as of" date is shown
            # explicitly so it never looks as fresh as the monthly M2 figure.
            velocity, gdp_asof, m2_gdp_ratio = None, None, None
            if len(gdp_s.dropna()) > 0:
                gd = gdp_s.dropna()
                gdp_latest = float(gd.iloc[-1])
                gdp_asof = gd.index[-1].strftime("%b %Y")
                # M2 as of the SAME month as the GDP print, not today's M2 —
                # comparing a quarterly-lagged GDP to today's M2 would
                # silently distort the ratio.
                m2_at_gdp_date = m2d.asof(gd.index[-1])
                if m2_at_gdp_date and m2_at_gdp_date > 0:
                    # M2/GDP derived DIRECTLY from velocity's own unrounded
                    # value, not as a second, independent division -- two
                    # separately-rounded divisions can drift apart by a
                    # rounding hair, which would contradict "M2/GDP is the
                    # explicit reciprocal of velocity" rather than just a
                    # second number that happens to be close.
                    _velocity_raw = gdp_latest / m2_at_gdp_date
                    velocity = round(_velocity_raw, 3)
                    m2_gdp_ratio = round(1.0 / _velocity_raw, 3)

            # ── Levels + trend history ───────────────────────────────────────
            c1, c2 = st.columns(2)
            c1.metric("M2 money supply", f"${m2_now:.2f}T")
            c2.metric("M1 money supply", f"${m1_now:.2f}T" if m1_now else "N/A")
            if len(m2d) > 24:
                _trend_df = pd.DataFrame({
                    "M2 ($T)": m2d.tail(120),
                    "M1 ($T)": m1d.reindex(m2d.tail(120).index, method="nearest")
                              if len(m1d) else None,
                }).dropna(how="all", axis=1)
                st.line_chart(_trend_df, height=220)
                st.caption("Trailing ~10 years, monthly. M1's 2020 discontinuity "
                          "(see definitions below) will show as a visible step, "
                          "not organic growth.")

            # ── Growth rates ────────────────────────────────────────────────
            st.markdown("**Growth rates**")
            g1, g2, g3 = st.columns(3)
            g1.metric("M2 YoY (nominal)", f"{m2_yoy:+.1f}%")
            g2.metric("M2 3M SAAR", f"{m2_3m_saar:+.1f}%" if m2_3m_saar is not None else "N/A",
                     help="Annualised 3-month pace — the leading read, same "
                          "convention as this dashboard's CPI 3M SAAR. Compare "
                          "against YoY to see whether the pace is "
                          "accelerating or decelerating right now.")
            g3.metric("M2 real YoY growth",
                     f"{real_m2_yoy:+.1f}%" if real_m2_yoy is not None else "N/A",
                     help="Nominal M2 YoY minus CPI YoY (NSA). The headline "
                          "number in this section — see definitions below.")

            # ── Velocity ────────────────────────────────────────────────────
            st.markdown("**Velocity**")
            v1, v2 = st.columns(2)
            v1.metric("M2 velocity", f"{velocity:.3f}" if velocity else "N/A",
                     help=f"Nominal GDP ÷ M2, as of {gdp_asof or 'N/A'} "
                          f"(GDP's own release date — quarterly, always "
                          f"lags the monthly M2 figures above).")
            v2.metric("M2 / GDP", f"{m2_gdp_ratio:.3f}" if m2_gdp_ratio else "N/A",
                     help="= 1 / velocity, shown as its reciprocal. NOT an "
                          "independent signal from velocity — the two numbers "
                          "carry identical information.")
            if gdp_asof:
                st.caption(f"Velocity and M2/GDP are as of {gdp_asof} — GDP's "
                          f"own quarterly cadence, not today's date. They will "
                          f"look stale relative to the monthly figures above "
                          f"by design; that's GDP's reporting lag, not a bug.")

            # ── Definitions & interpretation ────────────────────────────────
            with st.expander("📖 Definitions and how to read these correctly"):
                st.markdown(
"""
**M1** — physical currency in circulation plus demand deposits (checking
accounts), and since May 2020 also includes savings deposits, which the Fed
folded into M1 by reclassification, not by any actual change in money
creation. That reclassification produced a large, visible, artificial jump
in the M1 series in 2020 — the step you'll see in the trend chart above is
a definitional change, not real growth. **Treat M1 level comparisons across
that date as not directly comparable.**

**M2** — M1 plus savings accounts, small time deposits (under $100k), and
retail money market funds. Broader and more stable than M1; the more
commonly referenced "money supply" figure in financial commentary and the
one this framework treats as primary.

**Why M1 and M2 can look meaningfully different over the SAME period —
2021-2022 is a real example, not noise.** Neither is a direct measure of
Fed money printing; both are downstream of it (see the direct signal
further down this page: Total Assets and Bank Reserves). But they're
downstream in DIFFERENT ways. M1 is the most liquid slice — cash and
checking balances — so it reacts fastest when stimulus lands directly in
spendable accounts, and reacts fastest again when that money gets spent or
drawn back down. M2 adds savings accounts and money-market funds, where a
real portion of 2020-2021 stimulus was PARKED rather than spent —
households and businesses held it rather than immediately deploying it.
That's why M1 can look sharper and more transient across a period like
2021-2022 while M2 looks smoother and stickier over the same stretch: it's
a genuine difference in how liquid the underlying money is, not a flaw in
either series. Neither is "more correct" — they're answering "how much
directly spendable cash exists" (M1) versus "how much money exists across
spendable AND parked forms" (M2), which is a different question from
"how much did the Fed print," answered more precisely by the balance-sheet
numbers below.

**M2 YoY growth** — straightforward 12-month change. Useful for the big
picture, but lags real-time conditions by design — a shift in the pace of
money creation only shows up here months after it starts.

**M2 3-month SAAR** — the last 3 months' pace, annualised
(`((M2_now/M2_3mo_ago)^4 − 1) × 100`). The LEADING read: an inflection in
money-supply growth shows up here well before it moves the trailing YoY
number. Same construction as this dashboard's CPI 3M SAAR, for the same
reason — the trailing figure is the lagging confirmation, the SAAR is the
early signal.

**Real M2 growth (nominal minus CPI YoY)** — the most analytically useful
number in this section. In 2022, nominal M2 growth was still slightly
positive while CPI ran far hotter, so real M2 growth went negative for the
first time in decades — arguably a better read than the "M2 leads
inflation" framework that was popular at the time, since the negative real
print preceded the disinflation that followed. A negative real M2 growth
rate means the money stock is shrinking in purchasing-power terms even if
the nominal number looks fine — a genuine tightening of financial
conditions that the nominal figure alone hides.

**M2 velocity (nominal GDP ÷ M2)** — how many times the money stock
"turns over" into economic activity per year. Rising velocity means money
is changing hands faster — each dollar of the money stock is supporting
more transactions, generally associated with expansion or inflation
pressure building. Falling velocity means money is being held rather than
spent — hoarding, deleveraging, or precautionary saving. **Velocity fell
sharply and stayed structurally low from 2008 through the 2020s** — a
well-documented, still-debated phenomenon (low rates reducing the
opportunity cost of holding cash, post-crisis deleveraging, and changed
bank behavior are the leading explanations, with no full consensus). Do
not assume velocity will mean-revert to pre-2008 levels; there's no strong
evidence it will.

**M2 / GDP** — literally `1 ÷ velocity`, shown for readers who find "money
stock relative to the size of the economy" a more intuitive framing than
velocity's inverse. **This is not a second, independent signal** — it will
always move exactly opposite velocity, because they're the same fact
expressed two ways.

**Why GDP-based figures show an older date than M2 above them** — GDP is
released quarterly, with an initial estimate followed by multiple
revisions over the following months. Velocity and M2/GDP can only update
once a quarter, no matter how often M2 itself refreshes monthly. The date
label reflects GDP's own reporting lag; it is not evidence anything here
is broken.

**The standing caveat that applies to all of the above:** the widely
repeated "M2 leads inflation/markets with a lag" framework popularized in
2020–2022 broke down materially afterward — M2 growth decelerated sharply
in 2022 while CPI stayed elevated well past what naive M2-lag models
predicted, then M2 sat flat-to-declining for stretches while asset prices
kept climbing regardless. M2 is also mechanically downstream of the same
reserve/TGA/RRP dynamics already tracked above, plus bank credit creation
— real redundancy risk with the reserve-cushion section, not obviously
independent new information. Every metric here is context on the
liquidity backdrop, not a timing signal, and none of it feeds this
framework's regime classifier.
"""
                )
    except Exception as _e:
        st.caption(f"⚠ Money supply section unavailable: {_e}")

    def fmt_T(v):
        return f"${v:.2f}T" if v is not None else "N/A"
    def fmt_B(v):
        return f"${v:,.0f}B" if v is not None else "N/A"
    def fmt_wow(v):
        if v is None: return "N/A"
        sign = "+" if v >= 0 else ""
        clr  = "#5a9e47" if v >= 0 else "#e05252"
        return sign, v, clr

    # ── Fed posture classifier (v2) ─────────────────────────────────────────
    # PREVIOUS BUG: a single week of >= +$10B printed "QE EXPANDING ⚠" in red.
    # On 2026-08-12 a +$11.4B week tripped it — while the card immediately
    # beside it read "−24.6% from peak · QT progress". Two adjacent cards
    # telling opposite stories, and the alarming one was the artifact.
    #
    # Three problems with the old rule:
    #   1. NO PERSISTENCE. One noisy print fired it. H.4.1 bounces weekly on
    #      TGA swings and repo operations; real QE is a sustained programme.
    #   2. WRONG MAGNITUDE. During actual QE the sheet grew ~$120B/MONTH.
    #      +$11B/week annualises to ~$570B/yr, but the realised 12-month
    #      change is only ~+$108B (+1.6%). That is reserve-management growth,
    #      which the Fed itself distinguishes from QE.
    #   3. NO MIDDLE STATE. There was no label for "modest sustained
    #      expansion", so anything positive-and-persistent had to render as
    #      either QE or "flat".
    #
    # v2 requires BOTH persistence (4-week average) AND magnitude, and adds
    # the reserve-management state that describes what is actually happening.
    # v3 FIX: these were only ever SET inside the `if not fetch_status...:`
    # once-only-per-session branch above (same root cause already found and
    # fixed for the reserve-cushion status and Money Supply section). On any
    # render after the first cold-cache one in a session, that branch is
    # skipped, so raw.get(...) here returned None every time -- not just a
    # cosmetic N/A, but the ENTIRE QE/QT posture verdict below running on
    # missing inputs on every warm-cache render since this was built.
    # Self-contained fresh fetch here, independent of which branch of the
    # if/elif/else above actually populated the cache.
    _walcl_fresh = _bs_fresh("WALCL", 1e6)
    _wc = _walcl_fresh.dropna()
    wk4 = wk13 = yr52 = None
    if len(_wc) >= 5:
        wk4 = round((_wc.iloc[-1] - _wc.iloc[-5]) / 4 * 1000, 1)
    if len(_wc) >= 14:
        wk13 = round((_wc.iloc[-1] - _wc.iloc[-14]) / 13 * 1000, 1)
    if len(_wc) >= 53:
        yr52 = round((_wc.iloc[-1] - _wc.iloc[-53]) * 1000, 1)
    # Fall back to whatever the once-only branch may have set, only if the
    # fresh fetch itself failed entirely -- never silently prefer stale
    # session-cached numbers over a fresh read that succeeded.
    if wk4 is None:
        wk4 = raw.get("bs_4wk_avg_bn")
    if wk13 is None:
        wk13 = raw.get("bs_13wk_avg_bn")
    if yr52 is None:
        yr52 = raw.get("bs_52wk_change_bn")

    # ~$20B/wk ≈ $1T/yr — a genuine QE pace. ~$5B/wk ≈ $260B/yr — the
    # reserve-management band the Fed has been running.
    QE_WEEKLY_BN, RESERVE_MGMT_WEEKLY_BN, QT_WEEKLY_BN = 20.0, 5.0, -5.0

    if wk4 is None:
        # Not enough history to judge persistence — say so rather than
        # falling back to the single-week rule that caused this bug.
        bs_signal, bs_signal_clr = "Insufficient history", "#5c6475"
        bs_signal_note = ("Need 5+ weekly observations to assess persistence. "
                         "A single week is noise, not a posture.")
    elif wk4 >= QE_WEEKLY_BN and (wk13 is None or wk13 > 0):
        bs_signal, bs_signal_clr = "QE EXPANDING ⚠", "#e05252"
        bs_signal_note = (f"4-week average +${wk4:,.1f}B/wk sustained "
                         f"(≈${wk4*52/1000:,.1f}T/yr pace). This is a "
                         f"genuine expansion programme, not week-to-week "
                         f"noise.")
    elif wk4 >= RESERVE_MGMT_WEEKLY_BN:
        bs_signal, bs_signal_clr = "Reserve-management growth", "#d4913a"
        bs_signal_note = (f"4-week average +${wk4:,.1f}B/wk — modest "
                         f"sustained growth, well below a QE pace "
                         f"(≥${QE_WEEKLY_BN:,.0f}B/wk). The Fed distinguishes "
                         f"reserve-management purchases from QE; so does "
                         f"this classifier.")
    elif wk4 > QT_WEEKLY_BN:
        bs_signal, bs_signal_clr = "Flat / neutral", "#d4913a"
        bs_signal_note = (f"4-week average {wk4:+,.1f}B/wk — inside noise. "
                         f"Neither expanding nor shrinking meaningfully.")
    else:
        bs_signal, bs_signal_clr = "QT SHRINKING ✓", "#5a9e47"
        bs_signal_note = (f"4-week average {wk4:+,.1f}B/wk — sustained "
                         f"balance-sheet runoff.")

    if yr52 is not None:
        bs_signal_note += (f" 52-week change {yr52:+,.0f}B "
                          f"({yr52/6760:+.1f}% of the current sheet).")

    # ── The direct signal, explained ─────────────────────────────────────────
    # Added per a direct question: why does M1 look like a cleaner "money
    # printing" signal than M2 around 2021-2022? Answer -- neither M1 nor M2
    # IS the printing; both are downstream of it. The five numbers below ARE
    # the printing itself, not an inference from it.
    st.info(
        "💡 **This row is the direct signal.** QE is defined as the Fed "
        "expanding its own balance sheet — Total Assets and Bank Reserves "
        "below don't infer that expansion, they ARE it. Weekly, and "
        "unmixed with anything else. M1/M2 (Money Supply, above on this "
        "page) are downstream: monthly instead of weekly, and blended with "
        "fiscal policy and ordinary bank lending, which is exactly why "
        "M1 and M2 can tell different stories about the same period — "
        "M1's 2020 reclassification and its more liquid, faster-reacting "
        "composition make it swing more visibly than M2's stickier, "
        "savings-heavy mix, but neither is measuring the Fed's own "
        "purchases as directly as what's below."
    )

    # ── Top KPI row ─────────────────────────────────────────────────────────────
    k1, k2, k3, k4, k5 = st.columns(5)

    with k1:
        wow_sign = "+" if (wow_change or 0) >= 0 else ""
        wow_clr  = "#5a9e47" if (wow_change or 0) <= 0 else "#e05252"
        wow_str  = f"{wow_sign}{wow_change:.1f}B WoW" if wow_change is not None else "N/A"
        st.markdown(
            f'<div class="bs-kpi">'
            f'<div class="bs-kpi-val" style="color:#4a8fd4;">{fmt_T(total_assets)}</div>'
            f'<div class="bs-kpi-label">Total Assets</div>'
            f'<div class="bs-kpi-sub" style="color:{wow_clr};">{wow_str}</div>'
            f'</div>', unsafe_allow_html=True
        )
    with k2:
        st.markdown(
            f'<div class="bs-kpi">'
            f'<div class="bs-kpi-val" style="color:#d4913a;">{fmt_T(treasuries)}</div>'
            f'<div class="bs-kpi-label">Treasuries Held</div>'
            f'<div class="bs-kpi-sub">TREAST</div>'
            f'</div>', unsafe_allow_html=True
        )
    with k3:
        st.markdown(
            f'<div class="bs-kpi">'
            f'<div class="bs-kpi-val" style="color:#c76bdb;">{fmt_T(mbs)}</div>'
            f'<div class="bs-kpi-label">MBS Held</div>'
            f'<div class="bs-kpi-sub">WSHOMCB</div>'
            f'</div>', unsafe_allow_html=True
        )
    with k4:
        st.markdown(
            f'<div class="bs-kpi">'
            f'<div class="bs-kpi-val" style="color:#5a9e47;">{fmt_B(reserves)}</div>'
            f'<div class="bs-kpi-label">Bank Reserves</div>'
            f'<div class="bs-kpi-sub">WRESBAL</div>'
            f'</div>', unsafe_allow_html=True
        )
    with k5:
        dd_clr = "#5a9e47" if (drawdown or 0) > 5 else "#d4913a"
        st.markdown(
            f'<div class="bs-kpi">'
            f'<div class="bs-kpi-val" style="color:{dd_clr};">−{drawdown:.1f}%</div>'
            f'<div class="bs-kpi-label">From Peak ($8.97T)</div>'
            f'<div class="bs-kpi-sub">QT progress</div>'
            f'</div>' if drawdown is not None else
            f'<div class="bs-kpi"><div class="bs-kpi-val">N/A</div>'
            f'<div class="bs-kpi-label">From Peak</div></div>',
            unsafe_allow_html=True
        )

    # ── QE/QT Signal banner ─────────────────────────────────────────────────────
    st.markdown("<br>", unsafe_allow_html=True)
    # Show the actual PACE at three horizons, not just a label. The whole
    # reason the old classifier misfired is that a single WoW number was
    # doing work it cannot do — a reader could not see whether +$11B was a
    # one-week blip or a trend without the 4/13/52-week context beside it.
    _rate_bits = [
        f'WoW: {fmt_B(wow_change) if wow_change is not None else "N/A"}',
        f'4wk avg: {fmt_B(wk4) + "/wk" if wk4 is not None else "N/A"}',
        f'13wk avg: {fmt_B(wk13) + "/wk" if wk13 is not None else "N/A"}',
        f'52wk: {fmt_B(yr52) if yr52 is not None else "N/A"}',
    ]
    st.markdown(
        f'<div style="background:#13161b;border:1px solid #242830;'
        f'border-left:4px solid {bs_signal_clr};border-radius:10px;'
        f'padding:.85rem 1.25rem;margin-bottom:.4rem;">'
        f'<span style="font-size:.88rem;font-weight:700;color:{bs_signal_clr};">'
        f'Current Fed posture: {bs_signal}</span>'
        f'<span style="font-size:.78rem;color:#9aa3b2;margin-left:16px;">'
        + " | ".join(_rate_bits) +
        f'</span><br>'
        f'<span style="font-size:.76rem;color:#7a8394;">{bs_signal_note}</span>'
        f'<br><span style="font-size:.74rem;color:#5c6475;">'
        f'TGA: {fmt_B(tga)} | ON RRP: {fmt_B(rrp)} · '
        f'Thresholds: QE ≥ ${QE_WEEKLY_BN:.0f}B/wk sustained · '
        f'reserve-management ≥ ${RESERVE_MGMT_WEEKLY_BN:.0f}B/wk · '
        f'QT ≤ ${QT_WEEKLY_BN:.0f}B/wk'
        f'</span></div>',
        unsafe_allow_html=True
    )

    # ── Charts: Total Assets + Components ──────────────────────────────────────
    st.markdown('<p class="sec-label">Balance sheet history — 5 years</p>',
                unsafe_allow_html=True)

    chart_tab1, chart_tab2, chart_tab3 = st.tabs(
        ["📊 Total Assets", "🏛️ Holdings Breakdown", "💧 Liquidity Indicators"]
    )

    with chart_tab1:
        walcl_s = raw.get("bs_total_assets")
        if walcl_s is not None and len(walcl_s) > 0:
            vals = walcl_s.dropna().values
            idx  = walcl_s.dropna().index
            y_pad = (vals.max() - vals.min()) * 0.05

            fig = go.Figure()
            # Filled area
            fig.add_trace(go.Scatter(
                x=idx, y=[vals.min() - y_pad] * len(idx),
                line=dict(width=0), showlegend=False, hoverinfo="skip",
            ))
            fig.add_trace(go.Scatter(
                x=idx, y=vals,
                fill="tonexty",
                fillcolor="rgba(74,143,212,0.10)",
                line=dict(color="#4a8fd4", width=2),
                name="Total Assets (T)",
                hovertemplate="$%{y:.3f}T<extra>Total Assets</extra>",
            ))
            # Peak annotation
            fig.add_hline(
                y=8.965, line_dash="dot", line_color="#e05252", line_width=1.2,
                annotation_text="  Peak $8.97T (Apr 2022)",
                annotation_font_color="#e05252", annotation_font_size=10,
            )
            # Pre-COVID baseline
            fig.add_hline(
                y=4.17, line_dash="dot", line_color="#5c6475", line_width=1,
                annotation_text="  Pre-COVID baseline ~$4.2T",
                annotation_font_color="#5c6475", annotation_font_size=9,
            )
            fig.update_layout(
                paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                height=320, showlegend=False,
                margin=dict(t=20, b=40, l=60, r=30),
                xaxis=dict(showgrid=False, tickfont=dict(color="#5c6475", size=10),
                           linecolor="#242830"),
                yaxis=dict(gridcolor="#1a1e25", tickfont=dict(color="#5c6475", size=10),
                           linecolor="#242830",
                           range=[vals.min() - y_pad, vals.max() + y_pad],
                           tickprefix="$", ticksuffix="T"),
                hovermode="x unified",
            )
            st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})

            # WoW change bar chart (last 52 weeks)
            if len(walcl_s) >= 2:
                wk_changes = walcl_s.diff().dropna().tail(52) * 1000  # trillions → billions
                colors_bar = ["#e05252" if v >= 0 else "#5a9e47" for v in wk_changes.values]
                fig2 = go.Figure(go.Bar(
                    x=wk_changes.index, y=wk_changes.values,
                    marker_color=colors_bar,
                    hovertemplate="%{y:+.1f}B WoW<extra></extra>",
                ))
                fig2.update_layout(
                    paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                    height=160, showlegend=False, title="Weekly Change ($B) — last 52 weeks",
                    title_font=dict(size=12, color="#9aa3b2"),
                    margin=dict(t=30, b=30, l=60, r=20),
                    xaxis=dict(showgrid=False, tickfont=dict(color="#5c6475", size=9),
                               linecolor="#242830"),
                    yaxis=dict(gridcolor="#1a1e25", tickfont=dict(color="#5c6475", size=9),
                               linecolor="#242830", ticksuffix="B"),
                    hovermode="x unified",
                )
                st.plotly_chart(fig2, use_container_width=True, config={"displayModeBar": False})
        else:
            st.warning("Total assets data unavailable — check FRED connection.")

    with chart_tab2:
        c1, c2 = st.columns(2)
        for col, key_name, label, color, unit in [
            (c1, "bs_treasuries", "Treasury Securities Held ($T)", "#d4913a", "T"),
            (c2, "bs_mbs",        "MBS Held ($T)",                 "#c76bdb", "T"),
        ]:
            with col:
                s = raw.get(key_name)
                st.markdown(f"**{label}**")
                if s is not None and len(s) > 0:
                    vals = s.dropna().values
                    idx  = s.dropna().index
                    y_pad = (vals.max() - vals.min()) * 0.05
                    fig = go.Figure(go.Scatter(
                        x=idx, y=vals, line=dict(color=color, width=1.8),
                        hovertemplate=f"$%{{y:.3f}}{unit}<extra></extra>",
                    ))
                    fig.update_layout(
                        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                        height=220, showlegend=False,
                        margin=dict(t=5, b=30, l=50, r=15),
                        xaxis=dict(showgrid=False, tickfont=dict(color="#5c6475", size=9),
                                   linecolor="#242830"),
                        yaxis=dict(gridcolor="#1a1e25", tickfont=dict(color="#5c6475", size=9),
                                   linecolor="#242830",
                                   range=[vals.min() - y_pad, vals.max() + y_pad],
                                   tickprefix="$", ticksuffix=unit),
                        hovermode="x unified",
                    )
                    st.plotly_chart(fig, use_container_width=True,
                                    config={"displayModeBar": False})
                else:
                    st.info("Data unavailable")

    with chart_tab3:
        c1, c2, c3 = st.columns(3)
        liquidity_series = [
            (c1, "bs_reserves", "Bank Reserves ($B)",         "#5a9e47", "B"),
            (c2, "bs_tga",      "Treasury Gen. Account ($B)", "#d4913a", "B"),
            (c3, "bs_rrp",      "Overnight RRP ($B)",         "#4a8fd4", "B"),
        ]
        for col, key_name, label, color, unit in liquidity_series:
            with col:
                s = raw.get(key_name)
                st.markdown(f"**{label}**")
                if s is not None and len(s) > 0:
                    vals = s.dropna().values
                    idx  = s.dropna().index
                    y_pad = max((vals.max() - vals.min()) * 0.05, 10)
                    fig = go.Figure(go.Scatter(
                        x=idx, y=vals, line=dict(color=color, width=1.6),
                        hovertemplate=f"$%{{y:,.0f}}{unit}<extra></extra>",
                    ))
                    fig.update_layout(
                        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                        height=210, showlegend=False,
                        margin=dict(t=5, b=25, l=50, r=10),
                        xaxis=dict(showgrid=False, tickfont=dict(color="#5c6475", size=9),
                                   linecolor="#242830"),
                        yaxis=dict(gridcolor="#1a1e25", tickfont=dict(color="#5c6475", size=9),
                                   linecolor="#242830",
                                   range=[max(0, vals.min() - y_pad), vals.max() + y_pad],
                                   tickprefix="$", ticksuffix=unit),
                        hovermode="x unified",
                    )
                    st.plotly_chart(fig, use_container_width=True,
                                    config={"displayModeBar": False})
                    # Latest value badge
                    lv = float(vals[-1])
                    chg = float(vals[-1] - vals[-2]) if len(vals) >= 2 else None
                    chg_str = (f"{'▲' if chg >= 0 else '▼'} {abs(chg):,.0f}B WoW"
                               if chg is not None else "")
                    chg_clr = "#5a9e47" if (chg or 0) <= 0 else "#e05252"
                    if key_name == "bs_reserves":
                        chg_clr = "#5a9e47" if (chg or 0) >= 0 else "#e05252"
                    st.markdown(
                        f'<div style="text-align:center;font-size:.75rem;margin-top:-8px;">'
                        f'<b style="color:#e8eaf0;">${lv:,.0f}B</b> '
                        f'<span style="color:{chg_clr};">{chg_str}</span></div>',
                        unsafe_allow_html=True
                    )
                else:
                    st.info("Data unavailable")

    # ── Component detail cards ──────────────────────────────────────────────────
    st.markdown("---")
    st.markdown('<p class="sec-label">What each component signals for financial repression</p>',
                unsafe_allow_html=True)

    COMPONENTS = [
        {
            "title":  "Total Assets (WALCL)",
            "value":  fmt_T(total_assets),
            "series": "WALCL",
            "color":  "#4a8fd4",
            "sub":    f"Peak: $8.97T (Apr 2022) · QT drawdown: {drawdown:.1f}%" if drawdown else "Weekly Wednesday level",
            "why": (
                "The headline balance sheet number. Expanding = QE/monetary stimulus being injected. "
                "Shrinking = QT (quantitative tightening) draining liquidity. "
                "During financial repression, the Fed typically resumes balance sheet expansion "
                "to suppress long-term yields — watch for the trough and any reversal. "
                "The pre-COVID baseline was $4.2T. Peak QE reached $8.97T in April 2022."
            ),
        },
        {
            "title":  "Treasury Securities Held (TREAST)",
            "value":  fmt_T(treasuries),
            "series": "TREAST",
            "color":  "#d4913a",
            "sub":    "Direct suppression of Treasury yields",
            "why": (
                "When the Fed buys Treasuries, it artificially suppresses yields below what "
                "the free market would demand — the operational definition of financial repression. "
                "A resumption of Treasury purchases after QT ends is the most direct repression signal. "
                "Watch for: QT pause announcement, then renewed Treasury buying. "
                "Each $1T in purchases suppresses 10-yr yields by roughly 15-20 bps (Fed research)."
            ),
        },
        {
            "title":  "Mortgage-Backed Securities (WSHOMCB)",
            "value":  fmt_T(mbs),
            "series": "WSHOMCB",
            "color":  "#c76bdb",
            "sub":    "Housing market yield suppression",
            "why": (
                "MBS holdings suppress mortgage rates below market-clearing levels, "
                "stimulating the housing market and supporting real estate prices. "
                "During repression, MBS buying keeps 30-yr mortgage rates artificially low, "
                "amplifying the real estate wealth effect. The Fed has been allowing MBS to "
                "roll off during QT — any resumption of MBS buying signals deep repression."
            ),
        },
        {
            "title":  "Bank Reserves (WRESBAL)",
            "value":  fmt_B(reserves),
            "series": "WRESBAL",
            "color":  "#5a9e47",
            "sub":    "System liquidity buffer — watch for shortage signals",
            "why": (
                "Bank reserves are the buffer that prevents a repo market seizure (like Sept 2019). "
                "When reserves fall too low (below ~$3T), money market rates spike and the Fed "
                "is forced to inject liquidity. Low reserves = stress approaching. "
                "High reserves = ample liquidity, suppressed short rates. "
                "Current reading vs. the ~$3T 'comfortable minimum' is a key stability signal."
            ),
        },
        {
            "title":  "Treasury General Account — TGA (WTREGEN)",
            "value":  fmt_B(tga),
            "series": "WTREGEN",
            "color":  "#d4913a",
            "sub":    "Treasury's checking account at the Fed",
            "why": (
                "The TGA is the US Treasury's operating account. When the TGA is drawn down "
                "(spent), that money flows into bank reserves, injecting liquidity into the system — "
                "functionally similar to QE. When the TGA is rebuilt (debt ceiling lifted), it "
                "drains reserves, tightening financial conditions. "
                "A TGA rebuild after a debt ceiling resolution can tighten conditions by $500B+."
            ),
        },
        {
            "title":  "Overnight Reverse Repo — ON RRP (RRPONTSYD)",
            "value":  fmt_B(rrp),
            "series": "RRPONTSYD",
            "color":  "#4a8fd4",
            "sub":    "Excess liquidity parked at the Fed",
            "why": (
                "The RRP facility is where money market funds park excess cash overnight. "
                "Peak RRP ($2.55T in Dec 2022) signaled extreme liquidity — too much money "
                "chasing too few safe assets. As RRP drains toward zero, that liquidity "
                "enters the banking system. RRP near zero = liquidity fully deployed, "
                "reserves under pressure. Watch for RRP exhaustion as a liquidity cliff signal."
            ),
        },
    ]

    comp_cols = st.columns(2)
    for i, comp in enumerate(COMPONENTS):
        with comp_cols[i % 2]:
            st.markdown(
                f'<div class="bs-card" style="border-left-color:{comp["color"]};">'
                f'<div style="display:flex;justify-content:space-between;align-items:baseline;'
                f'flex-wrap:wrap;gap:6px;margin-bottom:4px;">'
                f'  <div class="bs-card-title">{comp["title"]}</div>'
                f'  <div class="bs-card-val" style="color:{comp["color"]};">{comp["value"]}</div>'
                f'</div>'
                f'<div class="bs-card-sub">'
                f'  FRED: <code style="color:#5c6475;">{comp["series"]}</code> · {comp["sub"]}'
                f'</div>'
                f'<div class="bs-card-why">{comp["why"]}</div>'
                f'</div>',
                unsafe_allow_html=True
            )

    # ── Historical context timeline ─────────────────────────────────────────────
    st.markdown("---")
    st.markdown('<p class="sec-label">Historical QE/QT cycle context</p>',
                unsafe_allow_html=True)

    HISTORY = [
        ("#5c6475", "Pre-GFC baseline (2007)",
         "Balance sheet ~$900B. Normal monetary operations. No financial repression via balance sheet."),
        ("#d4913a", "QE1 → QE3 (2008–2014)",
         "Balance sheet expanded from $900B to $4.5T. First systematic balance sheet repression. "
         "10-yr yield suppressed from 4%+ to sub-2%. Savers received negative real returns for 6 years."),
        ("#5a9e47", "QT1 (2017–2019)",
         "Balance sheet reduced from $4.5T to $3.8T before a repo market seizure in Sept 2019 "
         "forced the Fed to restart liquidity injections. Revealed the ~$3T reserve floor."),
        ("#e05252", "COVID QE (2020–2022)",
         "Balance sheet doubled from $4.2T to $8.97T in 24 months. "
         "Largest monetary expansion in Fed history. 10-yr yield suppressed to 0.55%."),
        ("#d4913a", "QT2 (2022–present)",
         "Balance sheet shrinking from $8.97T peak. ~$2T+ removed via passive roll-off. "
         "Process expected to pause when reserves approach ~$3T floor."),
        ("#e05252", "QT Pause → QE3? (2026+, scenario)",
         "New Fed chair (May 2026) expected to pause QT and potentially restart Treasury purchases "
         "to suppress yields — the operational activation of financial repression. "
         "Watch WALCL for a trough followed by resumption of balance sheet expansion."),
    ]

    for dot_clr, title, desc in HISTORY:
        st.markdown(
            f'<div class="timeline-entry">'
            f'<div class="tl-dot-bs" style="background:{dot_clr}22;border:1.5px solid {dot_clr};'
            f'color:{dot_clr};">●</div>'
            f'<div>'
            f'<div style="font-size:.88rem;font-weight:600;color:#e8eaf0;margin-bottom:2px;">{title}</div>'
            f'<div style="font-size:.78rem;color:#9aa3b2;line-height:1.5;">{desc}</div>'
            f'</div></div>',
            unsafe_allow_html=True
        )

    # ── Repression signal thresholds ────────────────────────────────────────────
    st.markdown("---")
    st.markdown('<p class="sec-label">Repression signal thresholds — what to watch</p>',
                unsafe_allow_html=True)

    thresholds = [
        ("Total assets begin rising WoW for 3+ consecutive weeks",
         "QE restart — direct balance sheet repression activated",
         "#e05252"),
        ("Treasury holdings stop declining (QT pause)",
         "Precursor to QE — Fed has stopped allowing roll-off; yield suppression about to resume",
         "#d4913a"),
        ("Bank reserves fall below $3.0T",
         "System approaching liquidity floor — Fed will be forced to inject; likely precedes QE restart",
         "#d4913a"),
        ("ON RRP facility reaches zero",
         "All excess liquidity fully deployed — reserves now the only buffer; system fragility increasing",
         "#e05252"),
        ("TGA rebuilt above $800B after debt ceiling resolution",
         "Massive reserve drain incoming — equivalent to passive QT of $500B+; watch for market stress",
         "#d4913a"),
        ("MBS purchases restart after being zero for 12+ months",
         "Deep repression signal — Fed explicitly subsidizing housing and suppressing mortgage rates",
         "#e05252"),
    ]

    for trigger, meaning, clr in thresholds:
        st.markdown(
            f'<div style="background:#13161b;border:1px solid #242830;border-left:3px solid {clr};'
            f'border-radius:8px;padding:.65rem 1rem;margin-bottom:6px;display:flex;gap:12px;">'
            f'<div style="flex:1;">'
            f'  <div style="font-size:.8rem;font-weight:600;color:#e8eaf0;margin-bottom:2px;">'
            f'  {trigger}</div>'
            f'  <div style="font-size:.75rem;color:#9aa3b2;">{meaning}</div>'
            f'</div></div>',
            unsafe_allow_html=True
        )

    st.markdown(
        "<div style='font-size:.72rem;color:#5c6475;margin-top:12px;line-height:1.6;'>"
        "<b>Data sources:</b> All series from FRED (Federal Reserve Bank of St. Louis). "
        "WALCL updated weekly (Wednesday level, released Thursday 4:30 PM ET). "
        "TREAST, WSHOMCB, WRESBAL, WTREGEN, RRPONTSYD all from H.4.1 release. "
        "Balance sheet values in trillions (total assets, holdings) or billions (liquidity). "
        "</div>",
        unsafe_allow_html=True
    )


# ─────────────────────────────────────────────────────────────────────────────
#  WEALTH-BUILDING ASSETS TAB
# ─────────────────────────────────────────────────────────────────────────────

# ── Asset definitions ─────────────────────────────────────────────────────────

ASSETS = [
    # ── BEFORE ────────────────────────────────────────────────────────────────
    {
        "phase": "before",
        "name": "TIPS — Treasury Inflation-Protected Securities",
        "tickers": ["SCHP", "VTIP", "TIP"],
        "primary_ticker": "SCHP",
        "category": "Inflation-Linked Bonds",
        "why": (
            "TIPS are the single best entry point while real yields are still positive (~2%). "
            "Principal adjusts with CPI every 6 months — the government literally cannot suppress "
            "your real return through inflation. Once repression activates and real yields go "
            "negative, this entry window closes. Lock in now."
        ),
        "allocation_before": 25,
        "allocation_during": 15,
        "allocation_after": 5,
        "expert": "Ray Dalio",
        "expert_quote": (
            "'The safest investment you can get right now is an inflation index bond. They offer "
            "a real return above inflation, providing a hedge against currency devaluation.' "
            "— Ray Dalio, Bridgewater Associates (2025)"
        ),
        "signal_enter": "TIPS real yield (DFII10) positive and above 1% — buy",
        "signal_exit":  "TIPS real yield goes deeply negative (< −1%) — reduce to short-duration only",
        "color": "#4a8fd4",
        "phase_color": "#185FA5",
    },
    {
        "phase": "before",
        "name": "Gold & Precious Metals",
        "tickers": ["GLD", "IAU", "GDX"],
        "primary_ticker": "GLD",
        "category": "Hard Money / Store of Value",
        "why": (
            "Gold has no yield to suppress — it is the asset governments cannot repress. "
            "In 2025, gold rose 48% as central banks globally accelerated de-dollarization. "
            "Dalio calls it 'the only asset that's not somebody else's liability.' "
            "Currently in a structural bull market driven by sovereign debt fears. "
            "GDX (gold miners) offers leveraged exposure with dividend income."
        ),
        "allocation_before": 15,
        "allocation_during": 20,
        "allocation_after": 5,
        "expert": "Ray Dalio / Paul Tudor Jones",
        "expert_quote": (
            "'Gold is a currency. It's the second-largest reserve currency. You're seeing "
            "changes in the monetary order. I would have 15% of my portfolio in gold.' "
            "— Ray Dalio, Greenwich Economic Forum (Oct 2025). "
            "Jeffrey Gundlach (DoubleLine): recommends up to 25% gold allocation."
        ),
        "signal_enter": "TIPS real yield < 1.5% AND breakeven inflation rising — gold accelerates",
        "signal_exit":  "Real rates normalize above 2% and fiscal consolidation confirmed",
        "color": "#d4913a",
        "phase_color": "#BA7517",
    },
    {
        "phase": "before",
        "name": "Dividend Growth Equities",
        "tickers": ["VYM", "DGRO", "BRK-B"],
        "primary_ticker": "VYM",
        "category": "Equity — Pricing Power",
        "why": (
            "Companies that raise dividends annually for 10+ years have proven pricing power — "
            "they pass inflation to consumers. When bonds are repressed to 0% real, a 3-5% "
            "dividend yield that grows 7-10% annually dominates. Buffett's Berkshire holds "
            "$370B+ in cash-rich businesses that thrive when others can't borrow cheaply."
        ),
        "allocation_before": 20,
        "allocation_during": 25,
        "allocation_after": 35,
        "expert": "Warren Buffett",
        "expert_quote": (
            "'Put 10% in short-term government bonds and 90% in a very low-cost S&P 500 index fund. "
            "I suggest Vanguard's. When companies sell things people need and can raise prices, "
            "they compound your returns regardless of inflation.' "
            "— Warren Buffett (instructions for estate trust, 2014, Berkshire shareholder letters)"
        ),
        "signal_enter": "Dividend yield of index > 10-yr TIPS real yield — equities dominate bonds",
        "signal_exit":  "Nominal bond yields rise above 5% — shift from dividend to total return",
        "color": "#5a9e47",
        "phase_color": "#3B6D11",
    },
    {
        "phase": "before",
        "name": "Real Estate Investment Trusts (REITs)",
        "tickers": ["VNQ", "O", "VICI"],
        "primary_ticker": "VNQ",
        "category": "Real Assets — Hard Property",
        "why": (
            "Real estate delivers two repression protections at once: rents reset with CPI, "
            "and fixed-rate mortgages erode in real terms. REITs legally distribute 90%+ of "
            "income as dividends. Industrial, self-storage, and apartment REITs are most "
            "inflation-sensitive. Hold in tax-advantaged accounts to avoid ordinary income tax."
        ),
        "allocation_before": 15,
        "allocation_during": 20,
        "allocation_after": 10,
        "expert": "Peter Lynch / John Templeton",
        "expert_quote": (
            "'Real estate has made more ordinary people wealthy than any other asset. "
            "Owning property during inflation is like holding a bond that reprices itself upward.' "
            "— Peter Lynch, Fidelity (Beating the Street). "
            "Lynch 29.2% avg annual return at Magellan Fund 1977-1990."
        ),
        "signal_enter": "CPI > 3% and Fed funds below CPI — real estate outperforms bonds decisively",
        "signal_exit":  "Real rates rise above 2% — cap rates must reset, trim REIT allocation",
        "color": "#c76bdb",
        "phase_color": "#7C3D9E",
    },

    # ── DURING ────────────────────────────────────────────────────────────────
    {
        "phase": "during",
        "name": "Energy & Natural Resources Equities",
        "tickers": ["XLE", "XOM", "PDBC"],
        "primary_ticker": "XLE",
        "category": "Commodities — Hard Assets",
        "why": (
            "Oil, gas, copper, and agriculture are the inputs to everything governments try to "
            "inflate away. Energy companies generate cash flows that scale directly with the "
            "prices being inflated. XME (metals & mining) gained 13% in 2022 while S&P fell 18%. "
            "During active repression, commodity producers are the best equity sector — "
            "they own the real thing governments can't print."
        ),
        "allocation_before": 10,
        "allocation_during": 15,
        "allocation_after": 0,
        "expert": "Stanley Druckenmiller",
        "expert_quote": (
            "'Never fight the Fed AND inflation at the same time — own what's real. "
            "Commodities and energy are the only assets that go up when everything else is being "
            "debased.' — Stanley Druckenmiller, Duquesne Capital. "
            "30%+ avg annual returns 1986-2010, never had a losing year."
        ),
        "signal_enter": "Fed cuts rates while CPI > 3% — commodity bull market confirmed",
        "signal_exit":  "CPI falls below 3% for 2+ consecutive months — reduce to zero",
        "color": "#d4913a",
        "phase_color": "#BA7517",
    },
    {
        "phase": "during",
        "name": "International Equity (Non-Repressed Economies)",
        "tickers": ["VEA", "EWG", "DODFX"],
        "primary_ticker": "VEA",
        "category": "International Diversification",
        "why": (
            "US financial repression weakens the dollar — which is a tailwind for foreign assets. "
            "European and EM stocks priced in stronger currencies deliver real USD gains even at "
            "flat local returns. German and Swiss equities often have positive real rates. "
            "European bank stocks currently offer ~7% real yield via dividends + buybacks "
            "(Algebris Investments, 2025). EM local currency bonds yield 5-10% real."
        ),
        "allocation_before": 10,
        "allocation_during": 15,
        "allocation_after": 15,
        "expert": "John Templeton",
        "expert_quote": (
            "'The four most dangerous words in investing are: this time it's different. "
            "Bull markets are born on pessimism, grown on skepticism. When the US debases, "
            "buy where they are not debasing — international diversification is not optional, "
            "it is essential.' — Sir John Templeton, founder of Templeton Growth Fund. "
            "15.8% avg annual return 1954-1992."
        ),
        "signal_enter": "USD index (DXY) breaks below 100 — dollar weakness confirms international thesis",
        "signal_exit":  "USD rallies above 105 AND US real rates normalize — rebalance back to domestic",
        "color": "#0F6E56",
        "phase_color": "#0F6E56",
    },
    {
        "phase": "during",
        "name": "Short-Duration Floating Rate / I-Bonds",
        "tickers": ["FLOT", "USFR", "Series I Bonds"],
        "primary_ticker": "FLOT",
        "category": "Cash Equivalent — Inflation-Indexed",
        "why": (
            "I Bonds (TreasuryDirect) adjust to CPI every 6 months with zero price volatility — "
            "you cannot lose principal, and the rate tracks actual inflation. Limited to $10K/yr. "
            "FLOT and USFR are floating-rate ETFs that reset with SOFR — they keep pace with "
            "a rising rate environment without duration risk. Best for the defensive cash portion "
            "of a portfolio during active repression."
        ),
        "allocation_before": 5,
        "allocation_during": 5,
        "allocation_after": 0,
        "expert": "Bill Gross",
        "expert_quote": (
            "'Duration is your enemy in a repressed rate environment heading toward normalization. "
            "Own the short end, own floaters — the long end will hurt you when the regime ends.' "
            "— Bill Gross, PIMCO. Built PIMCO into the world's largest bond fund. "
            "Managed Total Return Fund to 8.4% avg annual return over 27 years."
        ),
        "signal_enter": "Real policy rate negative AND CPI > 4% — floaters beat all fixed-rate instruments",
        "signal_exit":  "Fed begins hiking cycle in earnest — exit floaters, enter long nominal bonds",
        "color": "#4a8fd4",
        "phase_color": "#185FA5",
    },
    {
        "phase": "during",
        "name": "Bitcoin / Digital Scarcity Assets",
        "tickers": ["IBIT", "FBTC", "GBTC"],
        "primary_ticker": "IBIT",
        "category": "Alternative — Scarce Asset",
        "why": (
            "Fixed 21M supply cap means Bitcoin cannot be inflated away by central bank policy. "
            "Increasingly held by institutions as a 'digital gold' reserve. Dalio recommends "
            "a 'combination of gold and some bitcoin' as a fiat debasement hedge (2025). "
            "High volatility makes it speculative — appropriate at 2-5% of portfolio only. "
            "Spot Bitcoin ETFs (IBIT, FBTC) make access tax-efficient inside IRAs."
        ),
        "allocation_before": 3,
        "allocation_during": 5,
        "allocation_after": 3,
        "expert": "Paul Tudor Jones",
        "expert_quote": (
            "'Bitcoin reminds me of gold in the early 1970s. Every major central bank in the "
            "world is printing money... Bitcoin has everything to recommend it as a store of "
            "value at a time when fiat currencies are being debased.' "
            "— Paul Tudor Jones, Tudor Investment Corp. ~19% avg annual return since 1980."
        ),
        "signal_enter": "M2 money supply growth > 8% YoY AND real rates negative — debasement thesis active",
        "signal_exit":  "Regulatory crackdown OR real rates normalize above 2% — reduce to minimum",
        "color": "#e05252",
        "phase_color": "#A32D2D",
    },

    # ── AFTER ─────────────────────────────────────────────────────────────────
    {
        "phase": "after",
        "name": "Long-Duration Nominal Treasuries",
        "tickers": ["TLT", "VGLT", "EDV"],
        "primary_ticker": "TLT",
        "category": "Bonds — Lock-In High Nominal Yield",
        "why": (
            "When repression ends, nominal yields typically spike to a cycle peak before "
            "falling. Buying TLT at the yield peak locks in 5-6% coupons for 20-30 years. "
            "As rates fall from the cycle high, bond prices surge — the mirror image of the "
            "repression regime. This is the 1981 moment: buying 30-yr Treasuries at 15% "
            "generated extraordinary real returns through the next decade."
        ),
        "allocation_before": 0,
        "allocation_during": 0,
        "allocation_after": 25,
        "expert": "Bill Gross / Jeffrey Gundlach",
        "expert_quote": (
            "'The 30-year Treasury at a cycle peak yield is the greatest risk-adjusted "
            "opportunity in fixed income. Duration is your friend when the repression ends "
            "and rates begin to normalize downward from elevated levels.' "
            "— Jeffrey Gundlach, DoubleLine Capital. "
            "Known as 'Bond King' — DoubleLine Total Return +7.4% avg annual since 2009."
        ),
        "signal_enter": "10-yr yield near cycle high (> 5%) AND CPI falling for 6+ months — buy duration",
        "signal_exit":  "10-yr yield falls below 3% — fully harvested, rotate to equity",
        "color": "#4a8fd4",
        "phase_color": "#185FA5",
    },
    {
        "phase": "after",
        "name": "Growth & Technology Equities",
        "tickers": ["QQQ", "VGT", "MSFT"],
        "primary_ticker": "QQQ",
        "category": "Equity — Long Duration Growth",
        "why": (
            "High-growth technology equities are long-duration assets — their value depends on "
            "discounting future earnings at real rates. They suffer severely during repression "
            "(rising discount rates) but recover powerfully when real rates normalize and "
            "economic growth resumes. The post-repression growth boom is when growth stocks shine. "
            "Buffett's Berkshire entered Apple at scale in 2016 — an example of patient "
            "accumulation during distress and riding the normalization recovery."
        ),
        "allocation_before": 5,
        "allocation_during": 5,
        "allocation_after": 25,
        "expert": "Warren Buffett / Charlie Munger",
        "expert_quote": (
            "'It's far better to buy a wonderful company at a fair price than a fair company "
            "at a wonderful price. The best businesses compound at high rates — they are worth "
            "almost any price if the duration of the compounding is long enough.' "
            "— Charlie Munger, Berkshire Hathaway Vice Chairman. "
            "Berkshire Hathaway: 19.8% avg annual return 1965-2024 vs 10.2% for S&P 500."
        ),
        "signal_enter": "Real rates above 1.5% AND inflation below 3% for 6 months — growth rotation",
        "signal_exit":  "P/E > 35x on trailing earnings with inflation re-accelerating — reduce",
        "color": "#5a9e47",
        "phase_color": "#3B6D11",
    },
    {
        "phase": "after",
        "name": "Broad International Equity (Rebalanced)",
        "tickers": ["VT", "VXUS", "EFA"],
        "primary_ticker": "VT",
        "category": "Global Equity Diversification",
        "why": (
            "Post-repression, international equity remains attractive as dollar repatriation "
            "unwinds gradually. Dalio's All-Weather portfolio permanently holds international "
            "assets: 30% stocks (diversified globally). The Harvard endowment model allocates "
            "~40% to international equity and alternatives. Reducing home-country bias after "
            "a US repression cycle is a structural rebalancing, not a tactical trade."
        ),
        "allocation_before": 10,
        "allocation_during": 10,
        "allocation_after": 15,
        "expert": "Ray Dalio — All Weather",
        "expert_quote": (
            "'15 good uncorrelated return streams will lower risk by 80% while maintaining "
            "returns. No single country, no single asset. This is the Holy Grail of investing — "
            "true diversification across geographies and asset classes.' "
            "— Ray Dalio, Bridgewater Associates. "
            "All Weather Portfolio: ~9.7% avg annual return 1996-2023."
        ),
        "signal_enter": "Post-repression normalization confirmed — rebalance to permanent global allocation",
        "signal_exit":  "No exit — permanent strategic allocation for all-weather diversification",
        "color": "#0F6E56",
        "phase_color": "#0F6E56",
    },
]

PHASE_META = {
    "before": {
        "label":    "Phase 1 — Before Repression",
        "subtitle": "Now through mid-2026 estimated · Real TIPS yield ~2% · Set up while window is open",
        "color":    "#185FA5",
        "bg":       "#0d1a2e",
        "icon":     "🔵",
        "desc": (
            "Structural conditions are fully met but real rates remain positive. "
            "This is the last window to lock in positive real yields and accumulate hard assets "
            "before the operational trigger (Fed chair succession, May 2026) activates the regime. "
            "Priority: TIPS, gold, dividend equities, REITs. Eliminate long nominal bonds entirely."
        ),
    },
    "during": {
        "label":    "Phase 2 — During Active Repression",
        "subtitle": "2026–2029 estimated · Real rates negative · Savers taxed invisibly",
        "color":    "#A32D2D",
        "bg":       "#2a1818",
        "icon":     "🔴",
        "desc": (
            "Fed cuts rates despite inflation. TIPS real yields approach zero or negative. "
            "Nominal bonds are wealth destruction. Real assets and inflation-sensitive equity dominate. "
            "This is the core repression regime — the stealth tax on savers is fully active. "
            "Overweight: energy, commodities, international, gold, floating rate. "
            "Eliminate: long nominal Treasuries, cash savings, aggregate bond funds."
        ),
    },
    "after": {
        "label":    "Phase 3 — After Repression Ends",
        "subtitle": "2029+ estimated · Real rates normalize · Growth resumes",
        "color":    "#3B6D11",
        "bg":       "#152010",
        "icon":     "🟢",
        "desc": (
            "Repression ends when inflation forces a Volcker-style response OR fiscal consolidation "
            "reduces debt needs. Real rates normalize. Nominal bonds become extremely attractive at "
            "cycle-peak yields. Growth equities recover as discount rates fall. "
            "Rotate back toward traditional diversification. This phase may be 5–15 years away."
        ),
    },
}

INVESTOR_PROFILES = [
    {
        "name": "Ray Dalio",
        "firm": "Bridgewater Associates",
        "track": "~15% avg annual return 1975–2020 · World's largest hedge fund at $150B+ AUM",
        "repression_view": (
            "Compares 2025-2026 to the early 1970s. Recommends 15% gold, TIPS, and "
            "real assets as the core repression hedge. All-Weather Portfolio: 30% stocks, "
            "40% long bonds, 15% intermediate bonds, 7.5% gold, 7.5% commodities. "
            "In repression: overweight real assets vs. nominal bonds."
        ),
        "key_assets": ["GLD / IAU (15%)", "SCHP / TIPS (20%)", "VT global equity (30%)", "Commodities PDBC (7.5%)"],
        "color": "#d4913a",
    },
    {
        "name": "Warren Buffett",
        "firm": "Berkshire Hathaway",
        "track": "19.8% avg annual return 1965–2024 · Beat S&P 500 by ~2x over 60 years",
        "repression_view": (
            "Focuses on businesses with durable pricing power — companies that raise prices "
            "with inflation and compound free cash flow. Avoids gold ('unproductive asset'). "
            "Estate trust instruction: 90% S&P 500 index, 10% short-term Treasuries. "
            "Berkshire holds $370B+ cash — ready to buy distressed assets at cycle lows."
        ),
        "key_assets": ["BRK-B (conglomerate)", "S&P 500 index (90%)", "Short T-bills (10%)", "Consumer staples, energy, banks"],
        "color": "#5a9e47",
    },
    {
        "name": "Stanley Druckenmiller",
        "firm": "Duquesne Capital",
        "track": "30%+ avg annual return 1986–2010 · Never had a losing year",
        "repression_view": (
            "Macro-focused — tracks money supply, real rates, and central bank policy. "
            "In repression: heavily long gold, commodities, and hard assets. "
            "Short long-duration nominal bonds. Uses macro signals (TIPS yield, DXY) to "
            "time rotations. Does not hold losers — concentrated in highest-conviction positions."
        ),
        "key_assets": ["GLD (large position)", "Energy equities XLE", "Commodities", "Short TLT during repression"],
        "color": "#e05252",
    },
    {
        "name": "Paul Tudor Jones",
        "firm": "Tudor Investment Corp",
        "track": "~19% avg annual return since 1980 · Never had a losing year in 45 years",
        "repression_view": (
            "Called Bitcoin 'like gold in the early 1970s.' Advocates 'never fighting the Fed AND "
            "inflation simultaneously.' Holds gold and Bitcoin as joint monetary debasement hedges. "
            "Watches M2 money supply growth as primary repression signal — when M2 grows >8% "
            "with negative real rates, commodity and hard asset positions are maximum size."
        ),
        "key_assets": ["Gold (large position)", "Bitcoin 1-5%", "Commodity equities", "Inflation-linked bonds"],
        "color": "#c76bdb",
    },
    {
        "name": "Jeffrey Gundlach",
        "firm": "DoubleLine Capital",
        "track": "DoubleLine Total Return +7.4% avg annual since 2009 · 'New Bond King'",
        "repression_view": (
            "Recommends up to 25% gold during current environment (2025). "
            "Warns long-duration nominal bonds are 'return-free risk' when real rates are "
            "negative. Focus on short-duration floating rate during repression, then rotate "
            "to long Treasuries at the cycle peak yield. EM local-currency bonds offer "
            "5-10% real yields when dollar weakens — strong post-repression play."
        ),
        "key_assets": ["Gold up to 25%", "Short-duration TIPS/floaters", "EM local bonds (post-repression)", "Long TLT at yield peak"],
        "color": "#4a8fd4",
    },
    {
        "name": "Peter Lynch",
        "firm": "Fidelity Magellan Fund",
        "track": "29.2% avg annual return 1977–1990 · Best mutual fund performance ever recorded",
        "repression_view": (
            "Focused on 'invest in what you know' — real, tangible businesses with clear "
            "pricing power. Real estate, consumer staples with brand moats, and dividend "
            "growers are Lynch's inflation plays. 'Owning property during inflation is like "
            "holding a bond that reprices itself upward.' Avoided macroeconomic timing — "
            "instead focused on business fundamentals with strong cash flow."
        ),
        "key_assets": ["REITs VNQ", "Consumer staples (KO, PG, WMT)", "Dividend growers VYM", "Real estate direct ownership"],
        "color": "#0F6E56",
    },
]


def wealth_assets_tab(raw: dict):
    """Render the Wealth-Building Assets tab."""

    # ── CSS additions for this tab ─────────────────────────────────────────────
    st.markdown("""
    <style>
      .phase-header {
        border-radius: 10px; padding: 1rem 1.25rem; margin-bottom: 1.25rem;
        border-left: 4px solid;
      }
      .phase-title { font-size: 1rem; font-weight: 700; margin: 0 0 3px; }
      .phase-sub   { font-size: .78rem; margin: 0 0 8px; opacity: .75; }
      .phase-desc  { font-size: .82rem; line-height: 1.6; margin: 0; }

      .asset-card {
        background: #13161b; border: 1px solid #242830; border-radius: 10px;
        padding: 1rem 1.1rem; margin-bottom: 10px;
        border-left: 3px solid;
      }
      .asset-name   { font-size: .95rem; font-weight: 600; color: #e8eaf0; margin-bottom: 2px; }
      .asset-cat    { font-size: .7rem; font-family: monospace; letter-spacing: .06em;
                      text-transform: uppercase; color: #5c6475; margin-bottom: 10px; }
      .asset-why    { font-size: .8rem; color: #9aa3b2; line-height: 1.55; margin-bottom: 10px; }
      .asset-quote  { font-size: .78rem; color: #7a8299; line-height: 1.5;
                      border-left: 2px solid #2e343f; padding-left: 10px;
                      margin-bottom: 10px; font-style: italic; }
      .signal-row   { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 6px; }
      .signal-chip  { font-size: .7rem; padding: 3px 9px; border-radius: 5px;
                      font-family: monospace; }
      .sig-enter    { background: #152010; color: #5a9e47; border: 1px solid #1c2e14; }
      .sig-exit     { background: #2a1818; color: #e05252; border: 1px solid #3d1f1f; }

      .alloc-pill {
        display: inline-block; font-size: .75rem; font-weight: 600;
        padding: 4px 12px; border-radius: 20px; font-family: monospace;
        margin: 2px;
      }
      .pill-before { background: #0d1a2e; color: #4a8fd4; border: 1px solid #1a2e4a; }
      .pill-during { background: #2a1818; color: #e05252; border: 1px solid #3d1f1f; }
      .pill-after  { background: #152010; color: #5a9e47; border: 1px solid #1c2e14; }

      .investor-card {
        background: #13161b; border: 1px solid #242830; border-radius: 10px;
        padding: 1rem; margin-bottom: 10px;
      }
      .inv-name  { font-size: .95rem; font-weight: 700; color: #e8eaf0; margin-bottom: 1px; }
      .inv-firm  { font-size: .72rem; font-family: monospace; color: #5c6475; margin-bottom: 6px; }
      .inv-track { font-size: .75rem; font-weight: 600; margin-bottom: 8px; }
      .inv-view  { font-size: .8rem; color: #9aa3b2; line-height: 1.55; margin-bottom: 8px; }
      .inv-assets { font-size: .75rem; color: #5c6475; }
    </style>
    """, unsafe_allow_html=True)

    # ── Header ─────────────────────────────────────────────────────────────────
    st.markdown('<p class="sec-label">Wealth-building assets · Financial repression playbook</p>',
                unsafe_allow_html=True)
    st.markdown(
        "<span style='color:#9aa3b2;font-size:.85rem;'>"
        "Live prices tracked via Yahoo Finance · Guidance from the greatest investors "
        "of the last 50 years · Organized by repression phase"
        "</span>", unsafe_allow_html=True
    )

    # ── Data status ────────────────────────────────────────────────────────────
    WEALTH_TICKERS = ["SCHP","GLD","VYM","VNQ","XLE","VEA","FLOT","IBIT","TLT","QQQ","VT"]
    loaded  = [t for t in WEALTH_TICKERS if len(raw.get(f"wealth_{t}_series", pd.Series(dtype=float))) > 0]
    missing = [t for t in WEALTH_TICKERS if t not in loaded]

    if missing:
        with st.expander(f"⚠️ {len(missing)} ticker(s) not loaded: {', '.join(missing)} — click to see details"):
            st.markdown(
                f"**Loaded ({len(loaded)}):** {', '.join(loaded) if loaded else 'none'}\n\n"
                f"**Missing ({len(missing)}):** {', '.join(missing)}\n\n"
                "Missing tickers show 'Price unavailable' charts. "
                "Click **🔄 Refresh data** in the sidebar to retry, or check the 🔬 Diagnostics page."
            )
            for t in missing:
                s = raw.get(f"wealth_{t}_series", pd.Series(dtype=float))
                st.write(f"  `{t}`: Series length = {len(s)}")
    else:
        st.success(f"✅ All {len(WEALTH_TICKERS)} asset tickers loaded successfully", icon=None)

    st.markdown("<br>", unsafe_allow_html=True)

    # ── Current phase indicator ────────────────────────────────────────────────
    tips_yield = raw.get("tips_real_yield")
    real_rate  = raw.get("real_policy_rate")
    if tips_yield is not None and tips_yield <= 0 and real_rate is not None and real_rate <= 0:
        current_phase = "during"
    elif tips_yield is not None and tips_yield <= 1.0:
        current_phase = "transitioning"
    else:
        current_phase = "before"

    phase_msg = {
        "before":       ("🔵 PHASE 1 — BEFORE REPRESSION ACTIVE",
                         "Real TIPS yield still positive. Setup window is open — this is the time to position.",
                         "#185FA5"),
        "transitioning":("🟡 TRANSITIONING — REPRESSION APPROACHING",
                         "TIPS yield falling toward zero. New Fed chair incoming. Accelerate positioning now.",
                         "#854F0B"),
        "during":       ("🔴 PHASE 2 — ACTIVE REPRESSION",
                         "Real rates negative. Savers are being taxed. Hard assets and real equity are the play.",
                         "#A32D2D"),
    }
    msg, sub, clr = phase_msg[current_phase]
    st.markdown(
        f'<div style="background:#13161b;border:1px solid #242830;border-left:4px solid {clr};'
        f'border-radius:10px;padding:.85rem 1.1rem;margin-bottom:1.5rem;">'
        f'<div style="font-size:.88rem;font-weight:700;color:{clr};">{msg}</div>'
        f'<div style="font-size:.78rem;color:#9aa3b2;margin-top:3px;">{sub}</div>'
        f'</div>',
        unsafe_allow_html=True
    )

    # ── Phase tabs ─────────────────────────────────────────────────────────────
    ptab1, ptab2, ptab3, ptab4 = st.tabs([
        "🔵 Before Repression",
        "🔴 During Repression",
        "🟢 After Repression",
        "🧠 Investor Playbooks",
    ])

    for phase_key, ptab in [("before", ptab1), ("during", ptab2), ("after", ptab3)]:
        with ptab:
            meta = PHASE_META[phase_key]
            phase_assets = [a for a in ASSETS if a["phase"] == phase_key]

            # Phase header
            st.markdown(
                f'<div class="phase-header" style="background:{meta["bg"]}20;'
                f'border-color:{meta["color"]};color:{meta["color"]};">'
                f'<div class="phase-title">{meta["icon"]} {meta["label"]}</div>'
                f'<div class="phase-sub">{meta["subtitle"]}</div>'
                f'<div class="phase-desc" style="color:#9aa3b2;">{meta["desc"]}</div>'
                f'</div>',
                unsafe_allow_html=True
            )

            # Allocation summary bar
            alloc_key = f"allocation_{phase_key}"
            total_alloc = sum(a[alloc_key] for a in phase_assets)
            st.markdown(
                f'<div style="font-size:.75rem;color:#5c6475;margin-bottom:8px;">'
                f'Target allocation this phase: <b style="color:#e8eaf0;">{total_alloc}%</b> '
                f'(remaining {100-total_alloc}% in cash/equivalents or complementary assets)'
                f'</div>',
                unsafe_allow_html=True
            )

            # Assets
            for asset in phase_assets:
                alloc = asset[alloc_key]
                clr   = asset["color"]

                # Fetch live price for primary ticker
                ticker_prices = []
                for t in asset["tickers"][:2]:
                    safe_t = t.replace("-", "").replace(" ", "").replace(".", "-")
                    try:
                        price_series = raw.get(f"_wealth_{safe_t}")
                        if price_series is None:
                            pass  # fetched lazily below
                    except Exception:
                        pass

                st.markdown(
                    f'<div class="asset-card" style="border-left-color:{clr};">'
                    f'<div style="display:flex;justify-content:space-between;align-items:flex-start;'
                    f'flex-wrap:wrap;gap:6px;margin-bottom:6px;">'
                    f'  <div>'
                    f'    <div class="asset-name">{asset["name"]}</div>'
                    f'    <div class="asset-cat">{asset["category"]}</div>'
                    f'  </div>'
                    f'  <div style="text-align:right;">'
                    f'    <span class="alloc-pill pill-before">Before: {asset["allocation_before"]}%</span>'
                    f'    <span class="alloc-pill pill-during">During: {asset["allocation_during"]}%</span>'
                    f'    <span class="alloc-pill pill-after">After: {asset["allocation_after"]}%</span>'
                    f'  </div>'
                    f'</div>'

                    # Tickers row
                    f'<div style="margin-bottom:8px;">'
                    + "".join(
                        f'<span class="alloc-pill" style="background:#1a1e25;color:#9aa3b2;'
                        f'border:1px solid #2e343f;">{t}</span>'
                        for t in asset["tickers"]
                    )
                    + f'</div>'

                    # Why it works
                    f'<div class="asset-why">{asset["why"]}</div>'

                    # Expert quote
                    f'<div class="asset-quote">{asset["expert_quote"]}</div>'

                    # Entry / exit signals
                    f'<div class="signal-row">'
                    f'  <span class="signal-chip sig-enter">▶ ENTER: {asset["signal_enter"]}</span>'
                    f'</div>'
                    f'<div class="signal-row">'
                    f'  <span class="signal-chip sig-exit">◀ EXIT: {asset["signal_exit"]}</span>'
                    f'</div>'
                    f'</div>',
                    unsafe_allow_html=True
                )

            # Live price chart for phase
            st.markdown("---")
            st.markdown(f"**Live price charts — {meta['label']}**")
            chart_tickers = [(a["primary_ticker"], a["name"].split(" —")[0], a["color"])
                             for a in phase_assets]
            ccols = st.columns(min(3, len(chart_tickers)))
            for idx, (ticker, name, color) in enumerate(chart_tickers):
                with ccols[idx % 3]:
                    # Read from pre-fetched raw dict — no spinner needed
                    series = raw.get(f"wealth_{ticker}_series", pd.Series(dtype=float))

                    st.markdown(f"**{ticker}** — {name[:30]}")
                    if series is not None and len(series) > 10:
                        vals = series.dropna().values
                        y_pad = (vals.max() - vals.min()) * 0.06
                        fig = go.Figure(go.Scatter(
                            x=series.dropna().index,
                            y=vals,
                            line=dict(color=color, width=1.5),
                            fill="tonexty" if False else None,
                            hovertemplate="%{y:.2f}<extra></extra>",
                        ))
                        fig.update_layout(
                            paper_bgcolor="rgba(0,0,0,0)",
                            plot_bgcolor="rgba(0,0,0,0)",
                            margin=dict(t=5, b=25, l=35, r=10),
                            height=160,
                            showlegend=False,
                            xaxis=dict(showgrid=False,
                                       tickfont=dict(color="#5c6475", size=9),
                                       linecolor="#242830"),
                            yaxis=dict(gridcolor="#1a1e25",
                                       tickfont=dict(color="#5c6475", size=9),
                                       linecolor="#242830",
                                       range=[vals.min() - y_pad, vals.max() + y_pad]),
                            hovermode="x unified",
                        )
                        # Latest price annotation
                        latest_price = float(vals[-1])
                        chg_1m = (
                            (latest_price / float(vals[-22]) - 1) * 100
                            if len(vals) >= 22 else None
                        )
                        chg_str = (
                            f"{'▲' if chg_1m >= 0 else '▼'} {abs(chg_1m):.1f}% (1mo)"
                            if chg_1m is not None else ""
                        )
                        chg_clr = "#5a9e47" if (chg_1m or 0) >= 0 else "#e05252"
                        st.plotly_chart(fig, use_container_width=True,
                                        config={"displayModeBar": False})
                        st.markdown(
                            f'<div style="font-size:.75rem;text-align:center;margin-top:-10px;">'
                            f'<b style="color:#e8eaf0;">${latest_price:.2f}</b> '
                            f'<span style="color:{chg_clr};">{chg_str}</span>'
                            f'</div>',
                            unsafe_allow_html=True
                        )
                    else:
                        st.markdown(
                            '<div style="height:160px;display:flex;align-items:center;'
                            'justify-content:center;background:#13161b;border-radius:8px;'
                            'border:1px solid #242830;font-size:.75rem;color:#5c6475;">'
                            'Price unavailable</div>',
                            unsafe_allow_html=True
                        )

    # ── TAB 4: INVESTOR PLAYBOOKS ──────────────────────────────────────────────
    with ptab4:
        st.markdown('<p class="sec-label">Master investor playbooks — 50 years of proven returns</p>',
                    unsafe_allow_html=True)
        st.markdown(
            "<span style='color:#9aa3b2;font-size:.82rem;'>"
            "How the greatest capital allocators of the last half-century approach "
            "financial repression and inflation cycles."
            "</span><br><br>",
            unsafe_allow_html=True
        )

        for inv in INVESTOR_PROFILES:
            st.markdown(
                f'<div class="investor-card" style="border-left:3px solid {inv["color"]};">'
                f'<div class="inv-name">{inv["name"]}</div>'
                f'<div class="inv-firm">{inv["firm"]}</div>'
                f'<div class="inv-track" style="color:{inv["color"]};">📈 {inv["track"]}</div>'
                f'<div class="inv-view">{inv["repression_view"]}</div>'
                f'<div class="inv-assets"><b style="color:#5c6475;">Key repression assets: </b>'
                + " · ".join(
                    f'<span style="color:#9aa3b2;">{a}</span>'
                    for a in inv["key_assets"]
                )
                + f'</div></div>',
                unsafe_allow_html=True
            )

        # Consensus table
        st.markdown("---")
        st.markdown("**Consensus allocation — composite of all 6 investor frameworks**")
        consensus = [
            ("Gold / Precious Metals",       "GLD, IAU, GDX",       "10–20%",  "5%",    "#d4913a"),
            ("TIPS / Inflation Bonds",        "SCHP, VTIP, TIP",     "15–25%",  "5%",    "#4a8fd4"),
            ("Real Estate / REITs",           "VNQ, O, VICI",        "10–20%",  "10%",   "#c76bdb"),
            ("Dividend / Value Equity",       "VYM, BRK-B, DGRO",    "15–25%",  "35–40%","#5a9e47"),
            ("Energy / Commodities",          "XLE, PDBC, XOM",      "10–15%",  "0%",    "#d4913a"),
            ("International Equity",          "VEA, VT, DODFX",      "10–15%",  "15–20%","#0F6E56"),
            ("Floaters / I-Bonds / Cash",     "FLOT, USFR, I-Bonds", "5–10%",   "0%",    "#9aa3b2"),
            ("Long Nominal Treasuries",       "TLT, VGLT, EDV",      "0%",      "20–25%","#4a8fd4"),
            ("Growth / Tech Equity",          "QQQ, VGT, MSFT",      "0–5%",    "20–25%","#5a9e47"),
            ("Bitcoin (speculative)",         "IBIT, FBTC",          "2–5%",    "0–3%",  "#e05252"),
        ]
        header_html = (
            '<div style="display:grid;grid-template-columns:2fr 1.5fr 1fr 1fr 1fr;'
            'gap:8px;padding:.5rem .75rem;background:#1a1e25;border-radius:8px 8px 0 0;'
            'font-size:.72rem;font-family:monospace;color:#5c6475;text-transform:uppercase;'
            'letter-spacing:.06em;margin-bottom:2px;">'
            '<span>Asset class</span><span>Tickers</span>'
            '<span>Before</span><span>During</span><span>After</span></div>'
        )
        st.markdown(header_html, unsafe_allow_html=True)
        for asset_name, tickers, before, after, clr in consensus:
            during = before  # during = highest allocation period
            st.markdown(
                f'<div style="display:grid;grid-template-columns:2fr 1.5fr 1fr 1fr 1fr;'
                f'gap:8px;padding:.55rem .75rem;background:#13161b;border:1px solid #1a1e25;'
                f'border-left:3px solid {clr};font-size:.78rem;margin-bottom:2px;">'
                f'<span style="color:#e8eaf0;font-weight:500;">{asset_name}</span>'
                f'<span style="color:#5c6475;font-family:monospace;">{tickers}</span>'
                f'<span style="color:#4a8fd4;">{before}</span>'
                f'<span style="color:#e05252;">{during}</span>'
                f'<span style="color:#5a9e47;">{after}</span>'
                f'</div>',
                unsafe_allow_html=True
            )

        st.markdown(
            "<div style='font-size:.7rem;color:#5c6475;margin-top:8px;line-height:1.5;'>"
            "Composite of Dalio All-Weather, Buffett estate trust, Druckenmiller macro framework, "
            "Tudor Jones hard money thesis, Gundlach fixed income rotation, and Lynch real asset principles. "
            "Not investment advice — allocations vary materially by age, timeline, and risk tolerance."
            "</div>",
            unsafe_allow_html=True
        )


# ─────────────────────────────────────────────────────────────────────────────
#  DIAGNOSE PAGE
# ─────────────────────────────────────────────────────────────────────────────

def diagnose_page():
    """
    Hidden debug page — shows exactly what yfinance returns on this server.
    Accessible via the sidebar selector.
    """
    import inspect
    import sys

    st.markdown("## 🔬 Data Fetch Diagnostics")
    st.markdown(
        "This page tests every known yfinance fetch method and shows raw output. "
        "Use it to identify which method works on this server."
    )

    # ── Environment info ───────────────────────────────────────────────────────
    st.markdown("### Environment")
    try:
        import yfinance as yf
        yf_ver = yf.__version__
    except ImportError:
        yf_ver = "NOT INSTALLED"

    col1, col2, col3 = st.columns(3)
    col1.metric("Python", sys.version.split()[0])
    col2.metric("yfinance", yf_ver)
    col3.metric("pandas", pd.__version__)

    st.markdown("---")

    # ── Pick ticker to test ────────────────────────────────────────────────────
    ticker = st.selectbox("Ticker to test", ["KRE", "^TNX", "SPY"], index=0)
    period = st.selectbox("Period", ["5d", "1mo", "3mo", "1y", "5y"], index=0)

    st.info("💡 **Tip:** Test with `5y` period too — the chart uses 5 years of history and the column structure sometimes differs from short periods.")

    if st.button("▶ Run all fetch methods", type="primary"):

        results = {}

        # ── Method A: download(multi_level_index=False) ────────────────────────
        with st.expander("Method A — yf.download(multi_level_index=False)", expanded=True):
            try:
                params = list(inspect.signature(yf.download).parameters.keys())
                if "multi_level_index" not in params:
                    st.warning("multi_level_index param not available in this yfinance version — skipping")
                    results["A"] = None
                else:
                    df = yf.download(ticker, period=period, auto_adjust=True,
                                     progress=False, multi_level_index=False)
                    st.write(f"**Shape:** {df.shape}")
                    st.write(f"**Columns:** `{df.columns.tolist()}`")
                    st.write(f"**dtypes:**")
                    st.dataframe(df.dtypes.to_frame("dtype"), use_container_width=False)
                    st.write("**Head (3 rows):**")
                    st.dataframe(df.head(3))

                    if "Close" in df.columns:
                        s = df["Close"]
                        st.write(f"**df['Close'] type:** `{type(s).__name__}`")
                        if isinstance(s, pd.Series) and len(s) > 0:
                            st.success(f"✅ SUCCESS — latest Close: **{s.iloc[-1]:.4f}**")
                            results["A"] = s
                        elif isinstance(s, pd.DataFrame):
                            st.error(f"❌ df['Close'] returned a DataFrame, not a Series — MultiIndex leak")
                            st.dataframe(s.head(3))
                            results["A"] = None
                        else:
                            st.error("❌ Empty or unusable Close column")
                            results["A"] = None
                    else:
                        st.error(f"❌ No 'Close' column. All columns: `{df.columns.tolist()}`")
                        results["A"] = None
            except Exception as e:
                st.error(f"❌ Exception: `{type(e).__name__}: {e}`")
                results["A"] = None

        # ── Method B: Ticker.history() ─────────────────────────────────────────
        with st.expander("Method B — yf.Ticker().history(period=...)", expanded=True):
            try:
                t    = yf.Ticker(ticker)
                hist = t.history(period=period, auto_adjust=True)
                st.write(f"**Shape:** {hist.shape}")
                st.write(f"**Columns:** `{hist.columns.tolist()}`")
                st.write(f"**Index tz:** `{hist.index.tz}`")
                st.write("**Head (3 rows):**")
                st.dataframe(hist.head(3))

                if "Close" in hist.columns and len(hist) > 0:
                    val = hist["Close"].iloc[-1]
                    st.success(f"✅ SUCCESS — latest Close: **{val:.4f}**")
                    results["B"] = hist["Close"]
                else:
                    st.error("❌ No usable Close column")
                    results["B"] = None
            except Exception as e:
                st.error(f"❌ Exception: `{type(e).__name__}: {e}`")
                results["B"] = None

        # ── Method C: Ticker.history(start=, end=) ────────────────────────────
        with st.expander("Method C — yf.Ticker().history(start=..., end=...)", expanded=True):
            try:
                import datetime as dt
                end_dt   = dt.date.today()
                start_dt = end_dt - dt.timedelta(days=10)
                t    = yf.Ticker(ticker)
                hist = t.history(start=str(start_dt), end=str(end_dt))
                st.write(f"**Shape:** {hist.shape}")
                st.write(f"**Columns:** `{hist.columns.tolist()}`")
                st.write("**Head (3 rows):**")
                st.dataframe(hist.head(3))

                if "Close" in hist.columns and len(hist) > 0:
                    val = hist["Close"].iloc[-1]
                    st.success(f"✅ SUCCESS — latest Close: **{val:.4f}**")
                    results["C"] = hist["Close"]
                else:
                    st.error("❌ No usable Close column")
                    results["C"] = None
            except Exception as e:
                st.error(f"❌ Exception: `{type(e).__name__}: {e}`")
                results["C"] = None

        # ── Method D: fast_info ────────────────────────────────────────────────
        with st.expander("Method D — yf.Ticker().fast_info['last_price']", expanded=True):
            try:
                t     = yf.Ticker(ticker)
                price = t.fast_info["last_price"]
                st.write(f"**fast_info keys:** `{list(t.fast_info.keys())[:8]}`")
                if price and price > 0:
                    st.success(f"✅ SUCCESS — last_price: **{price:.4f}**")
                    results["D"] = price
                else:
                    st.error(f"❌ Invalid price: {price}")
                    results["D"] = None
            except Exception as e:
                st.error(f"❌ Exception: `{type(e).__name__}: {e}`")
                results["D"] = None

        # ── Method E: download() default with MultiIndex flatten ───────────────
        with st.expander("Method E — yf.download() default + manual MultiIndex flatten", expanded=True):
            try:
                df = yf.download(ticker, period=period, auto_adjust=True, progress=False)
                st.write(f"**Shape:** {df.shape}")
                st.write(f"**Column type:** `{type(df.columns).__name__}`")
                st.write(f"**Columns:** `{df.columns.tolist()}`")
                st.write("**Head (3 rows):**")
                st.dataframe(df.head(3))

                # Try all key formats
                found = False
                for key in [("Close", ticker), ("Close", ticker.replace("^", "")), "Close"]:
                    if key in df.columns:
                        s = df[key]
                        if isinstance(s, pd.Series) and len(s) > 0:
                            st.success(f"✅ SUCCESS via key `{key!r}` — latest: **{s.iloc[-1]:.4f}**")
                            results["E"] = s
                            found = True
                            break

                if not found:
                    # Try MultiIndex level search
                    if isinstance(df.columns, pd.MultiIndex):
                        close_cols = [(a, b) for (a, b) in df.columns if a == "Close"]
                        st.write(f"**MultiIndex 'Close' columns found:** `{close_cols}`")
                        if close_cols:
                            s = df[close_cols[0]]
                            if isinstance(s, pd.Series) and len(s) > 0:
                                st.success(f"✅ SUCCESS via MultiIndex search `{close_cols[0]}` — latest: **{s.iloc[-1]:.4f}**")
                                results["E"] = s
                                found = True

                    if not found:
                        st.error("❌ Could not extract Close from any key")
                        results["E"] = None
            except Exception as e:
                st.error(f"❌ Exception: `{type(e).__name__}: {e}`")
                results["E"] = None

        # ── Summary ────────────────────────────────────────────────────────────
        st.markdown("---")
        st.markdown("### Summary")
        working = [k for k, v in results.items() if v is not None]
        failing = [k for k, v in results.items() if v is None]

        if working:
            st.success(f"✅ Working methods: **{', '.join(working)}**")
            st.info(
                f"👉 Paste this output in chat. The fix will hardcode Method "
                f"**{working[0]}** as the primary fetch strategy in `data_fetcher.py`."
            )
        else:
            st.error(
                "❌ ALL methods failed. This likely means Yahoo Finance is being "
                "blocked by the server (common on Streamlit Cloud). "
                "Paste this output in chat — we'll switch KRE to an alternative source."
            )

        if failing:
            st.warning(f"Failing methods: {', '.join(failing)}")

    # ── 5Y period specific test ────────────────────────────────────────────────
    st.markdown("---")
    st.markdown("### 5-year period test (used by the chart)")
    st.markdown("The chart requests `period='5y'` — test that specifically:")
    if st.button("▶ Test KRE with period='5y'"):
        try:
            df = yf.download(
                "KRE", period="5y", auto_adjust=True,
                progress=False, multi_level_index=False,
            )
            st.write(f"**Shape:** {df.shape}")
            st.write(f"**Columns:** `{df.columns.tolist()}`")
            st.write(f"**Column type:** `{type(df.columns).__name__}`")
            st.write("**Head (3 rows):**")
            st.dataframe(df.head(3))
            st.write("**Tail (3 rows):**")
            st.dataframe(df.tail(3))

            if "Close" in df.columns:
                s = df["Close"]
                st.write(f"**df['Close'] type:** `{type(s).__name__}`")
                st.write(f"**df['Close'] dtype:** `{s.dtype}`")
                if isinstance(s, pd.Series) and len(s) > 0:
                    st.success(f"✅ 5y fetch OK — {len(s)} rows, "
                               f"range: {s.min():.2f} – {s.max():.2f}, "
                               f"latest: {s.iloc[-1]:.2f}")
                    st.line_chart(s, use_container_width=True)
                elif isinstance(s, pd.DataFrame):
                    st.error("❌ Close returned a DataFrame not a Series — MultiIndex leak despite multi_level_index=False")
                    st.dataframe(s.head())
                else:
                    st.error("❌ Close empty or wrong type")
            else:
                st.error(f"❌ No 'Close' column. Got: `{df.columns.tolist()}`")
        except Exception as e:
            st.error(f"❌ Exception: `{type(e).__name__}: {e}`")

    # ── FRED quick test ────────────────────────────────────────────────────────
    st.markdown("---")
    st.markdown("### FRED connection test")
    if st.button("▶ Test FRED (DFII10 — TIPS real yield)"):
        try:
            import requests
            url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFII10"
            resp = requests.get(url, timeout=10)
            if resp.status_code == 200:
                from io import StringIO
                df = pd.read_csv(StringIO(resp.text), parse_dates=["DATE"], index_col="DATE")
                df.columns = ["value"]
                df["value"] = pd.to_numeric(df["value"], errors="coerce")
                df = df.dropna()
                latest_val = df["value"].iloc[-1]
                latest_dt  = df.index[-1].date()
                st.success(f"✅ FRED OK — DFII10 latest: **{latest_val:.2f}%** as of {latest_dt}")
                st.line_chart(df.tail(252), use_container_width=True)
            else:
                st.error(f"❌ FRED returned HTTP {resp.status_code}")
        except Exception as e:
            st.error(f"❌ FRED connection failed: `{type(e).__name__}: {e}`")


# ─────────────────────────────────────────────────────────────────────────────
#  ROUTING
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    with st.sidebar:
        st.markdown("### Navigation")
        page = st.radio(
            label="",
            options=["📊 Dashboard", "🔬 Diagnostics"],
            index=0,
            label_visibility="collapsed",
        )
        st.markdown("---")
        st.markdown(
            "<div style='font-size:.72rem;color:#5c6475;line-height:1.6;'>"
            "Data: FRED · Yahoo Finance<br>"
            "Not investment advice."
            "</div>",
            unsafe_allow_html=True,
        )

    if page == "🔬 Diagnostics":
        diagnose_page()
    else:
        main()

