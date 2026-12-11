"""설정값: 자산군 프로필, 전략 파라미터, 리스크 한도.

수치 출처: ai협업트레이딩스킬 v4.4.4 references/strategy.md · asset-rules.md · scripts/backtest.py 기본값.
새 시장(국내·미국 주식)을 붙일 때는 AssetProfile과 MarketProfile만 추가하면 된다.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AssetProfile:
    """자산군별 거래 비용·비중 상한·익절폭."""
    name: str
    round_trip_cost_pct: float   # 왕복 비용(세금·수수료 + 슬리피지 편도 0.05%×2)
    max_weight_pct: float        # 단일 종목 최대 비중(갭 리스크 캡)
    tp1_min_pct: float           # 1차 익절 최소폭(평균가 대비)
    stop_buffer: float           # 확인 진입 손절 = 5봉 실제 저점 × (1 - buffer)


ASSETS: dict[str, AssetProfile] = {
    "crypto":   AssetProfile("crypto",   0.20, 15.0, 6.0, 0.005),
    "kr_stock": AssetProfile("kr_stock", 0.35, 20.0, 6.0, 0.002),
    "kr_etf":   AssetProfile("kr_etf",   0.25, 30.0, 3.5, 0.002),
    "us_stock": AssetProfile("us_stock", 0.35, 20.0, 6.0, 0.002),
    "us_etf":   AssetProfile("us_etf",   0.35, 30.0, 3.5, 0.002),
}


@dataclass(frozen=True)
class MarketProfile:
    """시장별 게이트·체결 시각. 확장 시 KR·US 항목을 채운다."""
    name: str
    gate_symbol: str | None      # 상승 추세 게이트 기준 종목(종가>EMA20>EMA60)
    daily_close_kst: str         # 일봉 마감 시각(KST). 신호 봉 종가 체결 기준
    decision_kst: str            # 일일 판정 실행 시각(마감 직전)


MARKETS: dict[str, MarketProfile] = {
    "CRYPTO": MarketProfile("CRYPTO", "KRW-BTC", "09:00", "08:55"),
    # 확장 예정 — 데이터·브로커 어댑터 구현 후 활성화
    "KR": MarketProfile("KR", "069500", "15:30", "15:20"),      # KODEX 200 게이트, 종가 단일가
    "US": MarketProfile("US", None, "06:00", "05:45"),          # VIX<25 게이트(별도 구현), MOC 주문
}


@dataclass
class StrategyParams:
    """확인 후 일괄 진입(스킬 4-1절 ②) 파라미터. 스킬 백테스트 기본값과 동일."""
    fib_lookback: int = 20
    dip_window: int = 5          # 최근 5봉 안에 피보 0.382 이하 터치
    fib_level: float = 0.382
    ema_fast: int = 9
    min_stop_pct: float = 2.0    # 진입가 대비 최소 손절폭(비용 제외)
    rr_min: float = 1.5          # 비용 반영 최소 손익비
    trail_ema: int = 20          # 1차 익절 후 잔량 트레일링 기준
    tp1_fraction: float = 0.5    # 1차 익절 비율
    a_time_stop: int = 3         # 유형 A(종목 EMA20<EMA60): 1차 익절 전 3봉 경과 시 청산
    b_check_day: int = 3         # 유형 B: 3봉째 종가 < 평균가면 청산
    b_max_hold: int = 10         # 유형 B: 1차 익절 전 최대 10봉
    max_hold: int = 20           # 전체 최대 보유 20봉
    min_bars: int = 80           # 판정에 필요한 최소 일봉 수(EMA60 안정화)
    # 2026-12-11 업비트 실데이터 검증(2018~2026, docs/DESIGN.md 6절)으로 코인 기본값을 정함:
    #   유형 A(종목 EMA20<EMA60)만 진입 + BTC 시장 게이트 미사용.
    #   스킬 원 규칙(유형 A·B 모두 + BTC 게이트)은 --skill-default 또는 allowed_regimes="AB", use_market_gate=True
    allowed_regimes: str = "A"   # 허용 유형: "AB" | "A" | "B"
    use_market_gate: bool = False


@dataclass
class RiskParams:
    """포트폴리오 한도(스킬 4-2절) + 자동매매용 차단 장치."""
    risk_per_trade_pct: float = 0.5   # 확인 진입 1회 허용 손실(계좌 대비)
    max_positions: int = 5
    max_exposure_pct: float = 100.0
    max_open_risk_pct: float = 3.0
    daily_loss_halt_pct: float = 3.0  # 당일 계좌 -3% 도달 시 신규 진입 중단
    max_consecutive_losses: int = 6   # 연속 손절 6회 시 신규 진입 중단(수동 해제)
    min_order_krw: float = 5000.0     # 업비트 최소 주문 금액


# 스킬 백테스트 코인 유니버스(업비트·바이낸스 동시 상장 메이저 8종)
DEFAULT_CRYPTO_UNIVERSE = ["KRW-BTC", "KRW-ETH", "KRW-XRP", "KRW-SOL",
                           "KRW-DOGE", "KRW-ADA", "KRW-LINK", "KRW-AVAX"]
MIN_TURNOVER_24H_KRW = 20_000_000_000  # 업비트 24h 거래대금 200억 원 이상


@dataclass
class Settings:
    market: str = "CRYPTO"
    asset: str = "crypto"
    universe: list[str] = field(default_factory=lambda: list(DEFAULT_CRYPTO_UNIVERSE))
    strategy: StrategyParams = field(default_factory=StrategyParams)
    risk: RiskParams = field(default_factory=RiskParams)

    @property
    def asset_profile(self) -> AssetProfile:
        return ASSETS[self.asset]

    @property
    def market_profile(self) -> MarketProfile:
        return MARKETS[self.market]
