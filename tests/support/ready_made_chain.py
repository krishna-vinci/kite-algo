from datetime import date, datetime, timedelta, timezone


class ReadyMadeChain:
    def __init__(self):
        self.expiry = (datetime.now(timezone.utc).date() + timedelta(days=20)).isoformat()
        self.now = datetime.now(timezone.utc)
        self.symbols = {}
        self.prices = {1: 100}
        self.expiry_by_symbol = {}
        self.per_expiry = {}
        self.rows = self._add_expiry(self.expiry)

    def add_next_expiry(self):
        expiry = (date.fromisoformat(self.expiry) + timedelta(days=7)).isoformat()
        self._add_expiry(expiry, offset=100)
        return expiry

    def _add_expiry(self, expiry, offset=0):
        rows = []
        for index, strike in enumerate(range(85, 120, 5)):
            row = {"strike": strike}
            for kind_index, kind in enumerate(("CE", "PE")):
                token = 100 + offset + index * 2 + kind_index
                symbol = f"NIFTY{expiry[2:7].replace('-', '')}{strike}{kind}"
                if offset:
                    symbol += "NEXT"
                price = {0: 8, 5: 4, 10: 2, 15: 1}[abs(strike - 100)]
                packet = {
                    "token": token, "tsym": symbol, "lot_size": 10, "ltp": price,
                    "delta": (0.5 - (strike - 100) * 0.02) - kind_index,
                    "gamma": 0.01, "theta": -1, "vega": 2, "iv": 0.15,
                    "updated_at": self.now.isoformat(),
                }
                self.prices[token] = price
                self.expiry_by_symbol[symbol] = expiry
                self.symbols[symbol] = (token, strike, kind)
                row[kind.lower()] = packet
            rows.append(row)
        self.per_expiry[expiry] = {"atm_strike": 100, "rows": rows}
        return rows

    def get_snapshot(self, underlying):
        if underlying != "NIFTY":
            return None
        return {
            "expiries": list(self.per_expiry), "spot_ltp": self.prices[1], "updated_at": self.now.isoformat(),
            "health": {"spot_live": True, "spot_age_sec": 0},
            "per_expiry": self.per_expiry,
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
