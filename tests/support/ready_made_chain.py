from datetime import datetime, timedelta, timezone


class ReadyMadeChain:
    def __init__(self):
        self.expiry = (datetime.now(timezone.utc).date() + timedelta(days=20)).isoformat()
        self.now = datetime.now(timezone.utc)
        self.rows = []
        self.symbols = {}
        self.prices = {1: 100}
        for index, strike in enumerate(range(85, 120, 5)):
            row = {"strike": strike}
            for kind_index, kind in enumerate(("CE", "PE")):
                token = 100 + index * 2 + kind_index
                symbol = f"NIFTY{self.expiry[2:7].replace('-', '')}{strike}{kind}"
                price = {0: 8, 5: 4, 10: 2, 15: 1}[abs(strike - 100)]
                packet = {
                    "token": token, "tsym": symbol, "lot_size": 10, "ltp": price,
                    "delta": (0.5 - (strike - 100) * 0.02) - kind_index,
                    "gamma": 0.01, "theta": -1, "vega": 2, "iv": 0.15,
                    "updated_at": self.now.isoformat(),
                }
                self.prices[token] = price
                self.symbols[symbol] = (token, strike, kind)
                row[kind.lower()] = packet
            self.rows.append(row)

    def get_snapshot(self, underlying):
        if underlying != "NIFTY":
            return None
        return {
            "expiries": [self.expiry], "spot_ltp": 100, "updated_at": self.now.isoformat(),
            "health": {"spot_live": True, "spot_age_sec": 0},
            "per_expiry": {self.expiry: {"atm_strike": 100, "rows": self.rows}},
        }

    def get_instrument_by_exchange_symbol(self, exchange, symbol):
        if exchange != "NFO" or symbol not in self.symbols:
            return None
        token, _, kind = self.symbols[symbol]
        return {
            "instrument_token": token, "tradingsymbol": symbol, "exchange": exchange,
            "instrument_type": kind, "lot_size": 10,
        }

    async def get_tick(self, token):
        if token in self.prices:
            return {"instrument_token": token, "last_price": self.prices[token], "received_at": self.now.isoformat()}

    async def get_last_price(self, token):
        return self.prices.get(token)
