"""A stand-in for Binance's file archive and API, for the long-store tests. Nothing here touches the network.

A contract is given as days of bars and settlements; the fake serves them the way the two sources do: listings as S3
XML in pages, monthly and daily zips with a CHECKSUM beside each, exchangeInfo, klines and fundingRate.
"""

import hashlib
import io
import json
import urllib.error
import zipfile
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, unquote, urlparse

KM, KD = "data/futures/um/monthly/klines/", "data/futures/um/daily/klines/"
FM = "data/futures/um/monthly/fundingRate/"
HOUR = 3_600_000
DAY_MS = 24 * HOUR


def ms(day):
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def days(first, last):
    d, out = date.fromisoformat(first), []
    while d <= date.fromisoformat(last):
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def missing(url):
    return urllib.error.HTTPError(url, 404, "Not Found", None, None)


class FakeBinance:
    def __init__(self, now):
        self.now = now
        self.info = {}  # symbol: exchangeInfo row
        self.bars = {}  # symbol: {day: (close, high, low, base, usd)} as the archive has them
        self.prints = {}  # symbol: {stamp: rate}
        self.api_bars = {}  # symbol: bars the API serves, when they differ from the archive's (an earlier life is gone)
        self.archive_from, self.month_to, self.day_to = "2020-01-01", "2026-11-30", "2026-12-15"
        self.not_in_month = {}  # symbol: days only the daily files have
        self.archived = set()
        self.calls, self.broken, self.page = [], {}, 1000
        self.funding_page = 1000  # the most settlements one fundingRate answer has, whatever was asked for

    def add(self, symbol, first, last, price=10.0, status="TRADING", onboard=None, settle=None, volume=100.0, funding=1e-4,
            listed=True, archived=True, kind="PERPETUAL", under="COIN", flat_to=None, drift=0.001):
        """Bars from first to last, each opening where the last closed; flat_to adds the bars printed after a settlement."""
        bars, close = self.bars.setdefault(symbol, {}), price
        for day in days(first, last):
            new = close * (1 + drift)
            bars[day] = (round(new, 8), round(max(close, new) * 1.01, 8), round(min(close, new) * 0.99, 8), volume,
                         round(volume * new, 4))
            close = new
            if funding is not None:
                for hour in (0, 8, 16):
                    self.prints.setdefault(symbol, {})[ms(day) + hour * HOUR] = funding
        if flat_to:
            for day in days(last, flat_to)[1:]:
                bars[day] = (bars[last][0],) * 3 + (0.0, 0.0)
        if listed:
            self.info[symbol] = {
                "symbol": symbol, "pair": symbol, "contractType": kind, "underlyingType": under, "status": status,
                "quoteAsset": "USDT", "marginAsset": "USDT", "onboardDate": ms(onboard or first) + 9 * HOUR,
                "deliveryDate": ms(settle) + 9 * HOUR if settle else 4133404800000}
        if archived:
            self.archived.add(symbol)

    # ---------------------------------------------------------------- the archive's files
    def keys(self, prefix):
        out = []
        for symbol in self.archived:
            bars = [d for d in sorted(self.bars.get(symbol, {})) if d >= self.archive_from]
            only_daily = self.not_in_month.get(symbol, ())
            monthly = sorted({d[:7] for d in bars if d <= self.month_to and d not in only_daily})
            out += [f"{KM}{symbol}/1d/{symbol}-1d-{m}.zip" for m in monthly]
            out += [f"{KD}{symbol}/1d/{symbol}-1d-{d}.zip" for d in bars if d <= self.day_to]
            stamps = {datetime.fromtimestamp(s / 1000, timezone.utc).strftime("%Y-%m-%d") for s in self.prints.get(symbol, {})}
            out += [f"{FM}{symbol}/{symbol}-fundingRate-{m}.zip"
                    for m in sorted({d[:7] for d in stamps if self.archive_from <= d <= self.month_to})]
        out = [k for k in out if k.startswith(prefix)]
        return sorted(out + [k + ".CHECKSUM" for k in out])

    def listing(self, query):
        prefix, delimiter = query.get("prefix", [""])[0], query.get("delimiter", [""])[0]
        marker, size = query.get("marker", [""])[0], min(self.page, int(query["max-keys"][0]))
        entries = []
        for key in self.keys(prefix):
            rest = key[len(prefix):]
            if delimiter and delimiter in rest:
                group = prefix + rest.split(delimiter)[0] + delimiter
                if ("p", group) not in entries:
                    entries.append(("p", group))
            else:
                entries.append(("k", key))
        entries = [e for e in entries if e[1] > marker]
        shown, more = entries[:size], len(entries) > size
        body = "".join(f"<CommonPrefixes><Prefix>{e}</Prefix></CommonPrefixes>" if kind == "p" else
                       f"<Contents><Key>{e}</Key></Contents>" for kind, e in shown)
        follow = f"<NextMarker>{shown[-1][1]}</NextMarker>" if more and delimiter else ""  # S3 sends it with a delimiter
        return (f'<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{follow}'
                f"<IsTruncated>{str(more).lower()}</IsTruncated>{body}</ListBucketResult>").encode()

    def text(self, key):
        name = key.rsplit("/", 1)[-1][:-4]
        if key.startswith(FM):
            symbol, month = name.split("-fundingRate-")
            rows = [(s, r) for s, r in sorted(self.prints[symbol].items())
                    if datetime.fromtimestamp(s / 1000, timezone.utc).strftime("%Y-%m") == month]
            return "calc_time,funding_interval_hours,last_funding_rate\n" + "".join(f"{s + 3},8,{r:.8f}\n" for s, r in rows)
        symbol, when = name.split("-1d-")
        left_out = self.not_in_month.get(symbol, ()) if key.startswith(KM) else ()
        rows = [(d, b) for d, b in sorted(self.bars[symbol].items()) if d.startswith(when) and d not in left_out]
        return "".join(f"{ms(d)},{b[0]},{b[1]},{b[2]},{b[0]},{b[3]},{ms(d) + DAY_MS - 1},{b[4]},9,1,1,0\n" for d, b in rows)

    def file(self, key):
        plain = key[:-len(".CHECKSUM")] if key.endswith(".CHECKSUM") else key
        if plain + ".CHECKSUM" not in self.keys(plain.rsplit("/", 1)[0]):
            raise missing(key)
        name = plain.rsplit("/", 1)[-1]
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w") as archive:
            archive.writestr(zipfile.ZipInfo(name.replace(".zip", ".csv")), self.text(plain))
        if key != plain:
            return f"{hashlib.sha256(blob.getvalue()).hexdigest()}  {name}\n".encode()
        return blob.getvalue()

    # ---------------------------------------------------------------- the one entrance
    def get(self, url, timeout=30, allowance="shared"):
        self.calls.append((allowance, url))
        for part, answer in self.broken.items():
            if part in unquote(url):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        if "amazonaws" in parsed.netloc:
            key = unquote(parsed.path).split("data.binance.vision", 1)[-1].lstrip("/")
            return self.listing(query) if not key else self.file(key)
        if parsed.path.endswith("exchangeInfo"):
            return json.dumps({"serverTime": int(self.now.timestamp() * 1000), "symbols": list(self.info.values())}).encode()
        symbol = query["symbol"][0]
        if symbol not in self.info:
            raise urllib.error.HTTPError(url, 400, "Bad Request", None, None)
        lo, hi, limit = int(query["startTime"][0]), int(query["endTime"][0]), int(query["limit"][0])
        if parsed.path.endswith("klines"):
            bars = self.api_bars.get(symbol, self.bars.get(symbol, {}))
            return json.dumps([[ms(d), str(b[0]), str(b[1]), str(b[2]), str(b[0]), str(b[3]), ms(d) + DAY_MS - 1, str(b[4])]
                               for d, b in sorted(bars.items()) if lo <= ms(d) <= hi][:limit]).encode()
        return json.dumps([{"symbol": symbol, "fundingTime": s, "fundingRate": f"{r:.8f}"}
                           for s, r in sorted(self.prints.get(symbol, {}).items()) if lo <= s <= hi][:min(limit, self.funding_page)]).encode()

    def asked(self, part):
        return [url for _, url in self.calls if part in unquote(url)]
