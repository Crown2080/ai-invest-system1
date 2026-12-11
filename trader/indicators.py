"""지표 계산. 스킬 market.py와 같은 산식(EMA 시드 = 첫 n개 단순평균)."""
from __future__ import annotations

import pandas as pd


def ema(series: pd.Series, n: int) -> pd.Series:
    """스킬 ema_series와 동일: 첫 n개 SMA로 시작, 이전 구간은 NaN."""
    out = pd.Series(float("nan"), index=series.index, dtype=float)
    if len(series) < n:
        return out
    k = 2 / (n + 1)
    vals = series.to_numpy(dtype=float)
    prev = vals[:n].mean()
    out.iloc[n - 1] = prev
    for i in range(n, len(vals)):
        prev = vals[i] * k + prev * (1 - k)
        out.iloc[i] = prev
    return out


def add_indicators(df: pd.DataFrame, fast: int = 9, trail: int = 20) -> pd.DataFrame:
    """EMA fast·20·60(게이트·유형 판정용)은 항상, 트레일링 기준 EMA는 추가로 계산한다."""
    df = df.copy()
    for n in sorted({fast, 20, 60, trail}):
        df[f"ema{n}"] = ema(df["close"], n)
    return df


def fib_pullback(high: pd.Series, low: pd.Series, level: float) -> float:
    """구간 내 스윙 고점에서 (고점-저점)×level 만큼 되돌린 가격."""
    hi, lo = float(high.max()), float(low.min())
    return hi - (hi - lo) * level


def uptrend(close: float, ema20: float, ema60: float) -> bool:
    """시장 게이트: 종가 > EMA20 그리고 EMA20 > EMA60."""
    if pd.isna(ema20) or pd.isna(ema60):
        return False
    return close > ema20 > ema60
