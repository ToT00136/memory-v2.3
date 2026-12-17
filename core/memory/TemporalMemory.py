"""Conservative date extraction from source-anchored text; never infers durations."""
from calendar import monthrange
from datetime import datetime, date, timedelta, timezone
import re


# Longer phrases and their narrower calendar qualifiers must remain one match.
# Do not read unsupported 上上周 / 大大前天 as a shorter relative expression.
_RELATIVE_DATE = re.compile(
    r'(?P<day>(?<!大)(?:大前天|前天)|昨天|今日|今天|明天|yesterday|today|tomorrow)'
    r'|(?P<week>(?<!上)(?:上周|上个星期|上礼拜))(?P<weekday>[一二三四五六日天])?'
    r'|(?P<month>(?<!上)(?:上个月|本月|下个月)|last month|this month|next month)'
    r'|(?P<year>(?<![大前])(?:去年|前年))'
    r'(?:(?P<year_half>上半年)|(?P<year_month>\d+)月(?:(?P<year_day>\d+)[日号]?)?)?'
    r'|(?P<half>(?<![上年])上半年)', re.I)


class TemporalMemory:
    @staticmethod
    def source_date(observed_at, timezone_name):
        """Convert an observation using its explicit zone, without guessing one.

        UTC and numeric offsets do not need the optional IANA database. Missing
        zones stay unresolved; an omitted zone is not the server's local zone.
        """
        if type(observed_at) is not int or observed_at <= 0 or not isinstance(timezone_name, str):
            return None
        if timezone_name.upper() in ('UTC', 'GMT', 'Z', 'ETC/UTC', 'ETC/GMT'):
            zone = timezone.utc
        else:
            offset = re.fullmatch(r'(?:UTC|GMT)?([+-])(\d{2})(?::?(\d{2}))?', timezone_name, re.I)
            if offset:
                hours, minutes = int(offset[2]), int(offset[3] or 0)
                if hours > 23 or minutes > 59:
                    return None
                delta = timedelta(hours=hours, minutes=minutes)
                zone = timezone(delta if offset[1] == '+' else -delta)
            else:
                try:
                    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
                    zone = ZoneInfo(timezone_name)
                except (ZoneInfoNotFoundError, ValueError):
                    return None
        try:
            return datetime.fromtimestamp(observed_at / 1000, zone).date()
        except (ValueError, OverflowError, OSError):
            return None

    @staticmethod
    def _precision(full_text, matched, precision, start, end):
        folded=full_text.casefold(); at=folded.find(matched.casefold())
        prefix=full_text[max(0,at-16):at]; suffix=full_text[at+len(matched):at+len(matched)+8]
        pre=re.search(r'(?:约|大约|左右|大概|roughly|about|approximately)\s*$',prefix,re.I)
        post=re.match(r'\s*(左右|approximately|about|roughly)',suffix,re.I)
        approx=bool(pre or post)
        phrase=(pre.group(0)+matched if pre else matched+(post.group(0) if post else ''))
        return {'text':phrase,'precision':('approx_'+precision if approx else precision),
                'eventStart':None if approx else start,'eventEnd':None if approx else end}

    @staticmethod
    def derive(text, sources, timezone_name=None):
        """Resolve a literal claim against every cited source, without voting.

        Unknown observations cannot anchor relative dates. Distinct supported
        intervals remain unresolved conflicts, independent of source order.
        """
        periods = []
        for source in sources:
            if text.casefold() not in source["text"].casefold():
                continue
            period = TemporalMemory.parse(text, source["observed_at"], timezone_name,
                                          source.get("anchor_date"), bool(source.get("time_unknown")))
            # A known observation without a usable calendar anchor is unresolved
            # too; never assume UTC or the current server timezone.
            if period is None:
                period = TemporalMemory.parse(text, time_unknown=True)
            if period:
                periods.append(period)
        if not periods:
            return None
        intervals = {(p["eventStart"], p["eventEnd"]) for p in periods if p["eventStart"] and p["eventEnd"]}
        if len(intervals) > 1:
            return {"text": periods[0]["text"], "precision": "conflict", "eventStart": None, "eventEnd": None}
        if intervals:
            return next(p for p in periods if p["eventStart"] and p["eventEnd"])
        return periods[0]

    @staticmethod
    def parse(text, observed_at=None, timezone_name=None, anchor_date=None, time_unknown=False):
        """Resolve calendar periods from a source anchor, never the current date.

        Weeks run Monday through Sunday; 上半年 is January through June of
        the anchor's year, optionally qualified by 去年 or 前年.
        """
        if not isinstance(text, str): return None
        if time_unknown:
            observed_at, anchor_date = None, None
        anchor=None
        if isinstance(anchor_date,str):
            try: anchor=date.fromisoformat(anchor_date)
            except ValueError: return None
        else:
            anchor=TemporalMemory.source_date(observed_at, timezone_name)
        m=re.search(r'(?<!\d)(20\d{2})-(\d{1,2})-(\d{1,2})(?!\d)',text)
        if m:
            try: d=date(*map(int,m.groups()))
            except ValueError: return None
            return TemporalMemory._precision(text,m.group(0),'day',d.isoformat(),d.isoformat())
        m=re.search(r'(?<!\d)(20\d{2})年(\d{1,2})月(\d{1,2})日?',text)
        if m:
            try: d=date(*map(int,m.groups()))
            except ValueError: return None
            return TemporalMemory._precision(text,m.group(0),'day',d.isoformat(),d.isoformat())
        m=re.search(r'(?<!\d)(20\d{2})(?:年|-)(\d{1,2})(?:月)?(?![-\d])',text)
        if m:
            try:
                year,month=map(int,m.groups());start=date(year,month,1);end=date(year,month,monthrange(year,month)[1])
            except ValueError:return None
            return TemporalMemory._precision(text,m.group(0),'month',start.isoformat(),end.isoformat())
        # Retain the existing day-before-month preference when a claim contains
        # multiple relative expressions. Absolute dates still take precedence.
        m = min(_RELATIVE_DATE.finditer(text), default=None,
                key=lambda match: (0 if match.group('day') else 1 if match.group('month') else 2,
                                   match.start()))
        if m is None:
            return None
        if time_unknown:
            return {'text':m.group(0),'precision':'unknown','eventStart':None,'eventEnd':None}
        if anchor is None:
            return None
        try:
            if m.group('day'):
                delta = {'大前天': -3, '前天': -2, '昨天': -1, 'yesterday': -1,
                         '明天': 1, 'tomorrow': 1}.get(m.group('day').casefold(), 0)
                start = end = anchor + timedelta(days=delta)
                precision = 'day'
            elif m.group('week'):
                # weekday() is Monday=0, including for Sunday anchors.
                start = anchor - timedelta(days=anchor.weekday() + 7)
                weekday = m.group('weekday')
                if weekday:
                    start += timedelta(days={'一': 0, '二': 1, '三': 2, '四': 3,
                                             '五': 4, '六': 5, '日': 6, '天': 6}[weekday])
                    end, precision = start, 'day'
                else:
                    end, precision = start + timedelta(days=6), 'week'
            elif m.group('month'):
                word = m.group('month').casefold()
                delta = -1 if word in ('上个月', 'last month') else 1 if word in ('下个月', 'next month') else 0
                month = anchor.month - 1 + delta
                year, month = anchor.year + month // 12, month % 12 + 1
                start = date(year, month, 1)
                end, precision = date(year, month, monthrange(year, month)[1]), 'month'
            else:
                year = anchor.year
                if m.group('year'):
                    year -= 1 if m.group('year') == '去年' else 2
                if m.group('half') or m.group('year_half'):
                    start, end, precision = date(year, 1, 1), date(year, 6, 30), 'half_year'
                elif m.group('year_month'):
                    month = int(m.group('year_month'))
                    if m.group('year_day'):
                        start = end = date(year, month, int(m.group('year_day')))
                        precision = 'day'
                    else:
                        start = date(year, month, 1)
                        end, precision = date(year, month, monthrange(year, month)[1]), 'month'
                else:
                    start, end, precision = date(year, 1, 1), date(year, 12, 31), 'year'
        except (ValueError, OverflowError):
            # Impossible qualified dates and calendar underflow stay unresolved.
            return None
        return TemporalMemory._precision(text, m.group(0), precision, start.isoformat(), end.isoformat())
