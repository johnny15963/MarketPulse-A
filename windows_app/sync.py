from concurrent.futures import ThreadPoolExecutor, CancelledError
import time

from .core import completed, now, stamp, valid_day


class Stopped(Exception):
    pass


class SyncEngine:
    def __init__(self, store, feed, clock=now, stop_event=None, deadline=None):
        self.store, self.feed, self.clock = store, feed, clock
        self.stop_event, self.deadline = stop_event, deadline
        self.mode = ''

    def check(self):
        if self.stop_event is not None and self.stop_event.is_set():
            raise Stopped('同步已暂停，下次继续补缺')
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise Stopped('本次同步达到时限，已保存批次保留，下次继续')

    def progress(self, message):
        self.check()
        self.store.mark(f'job:{self.mode}', self.clock().date().isoformat(), 'running', message)

    def attempt(self, category, day, action, mark_ready=True):
        self.check()
        try:
            action()
            # A successful bulk request may still omit the requested last day.
            # coverage() owns each day in that case, including pending disclosure.
            if mark_ready:
                self.store.mark(category, day, 'ready', '已保存')
            return True
        except Stopped:
            raise
        except CancelledError:
            raise Stopped('同步已暂停，下次继续补缺')
        except Exception as exc:
            label = {'calendar': '交易日', 'minutes': '市场分时', 'turnover': '日成交额', 'financing': '融资余额'}.get(category, category.replace('close:', '指数 ').replace('strength:', '分时指数 '))
            detail = str(exc).splitlines()[0][:140] if str(exc) else type(exc).__name__
            self.store.mark(category, day, 'error', f'{label}请求或校验失败：{detail}；保留已有数据')
            return False

    def run(self, mode, selected=None, revise_recent=True):
        self.mode = mode
        day = self.clock().date().isoformat()
        try:
            self.live() if mode == 'live' else self.history(selected, revise_recent)
            self.store.mark(f'job:{mode}', day, 'idle', '本轮同步结束；以各项入库数量为准')
        except Stopped as exc:
            self.store.mark(f'job:{mode}', day, 'paused', str(exc))
        except Exception as exc:
            self.store.mark(f'job:{mode}', day, 'error', f'同步未完成（{type(exc).__name__}），已保存记录不受影响')
            raise

    def live(self):
        today = self.clock().date().isoformat()
        self.progress('更新分时累计成交额')
        def amount():
            rows = [r for r in self.feed.cumulative() if r['day'] <= today]
            self.check()
            if not rows:
                raise ValueError('分时为空')
            self.store.save('minutes', rows)
        self.attempt('minutes', today, amount)
        self.progress('更新平均股价及全A分时')
        def strength(symbol):
            def fetch():
                rows = [r for r in self.feed.strength(symbol) if r['day'] <= today]
                self.check()
                if not rows:
                    raise ValueError('分时指数为空')
                self.store.save('minutes', rows)
            self.attempt('strength:'+symbol, today, fetch)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(strength, ('800005', '883421')))

    def history(self, selected=None, revise_recent=True):
        today = self.clock().date().isoformat()
        self.progress('确认实际交易日')
        def calendar():
            days = sorted(set(d for d in self.feed.calendar() if valid_day(d) and d <= today))
            if len(days) < 20:
                raise ValueError('实际交易日不足20日')
            self.store.sessions(days)
        self.attempt('calendar', today, calendar)
        local = self.store.view(selected, self.clock())
        window = local['window']
        if not window:
            return
        end = window[-1]
        self.progress('补采融资余额')
        known = {r['day'] for r in local['financing']}
        if revise_recent or any(d not in known for d in window):
            def financing():
                rows = [r for r in self.feed.financing(end) if r['day'] <= end and completed(r['day'], self.clock())]
                if not rows:
                    raise ValueError('融资源为空')
                self.check()
                self.store.save('financing', rows)
                self.coverage('financing', window, rows, known, '融资余额')
            self.attempt('financing', end, financing, mark_ready=False)
        for symbol in ('800005', '830000', '883421'):
            self.progress('补采指数收盘 '+symbol)
            local = self.store.view(selected, self.clock())
            known = {r['day'] for r in local['closes'] if r['symbol'] == symbol}
            if not revise_recent and all(d in known for d in window):
                continue
            def closes(symbol=symbol, known=known):
                rows = [r for r in self.feed.closes(symbol, end) if r['day'] <= end and completed(r['day'], self.clock())]
                if not rows:
                    raise ValueError('指数收盘为空')
                self.check()
                self.store.save('closes', rows)
                self.coverage('close:'+symbol, window, rows, known, '指数 '+symbol)
            self.attempt('close:'+symbol, end, closes, mark_ready=False)
        # Bulk histories may have supplied earlier actual sessions for a selected old date.
        local = self.store.view(selected, self.clock())
        window = local['window']
        known = {r['day'] for r in local['turnovers']}
        todo = sorted({d for d in window if d not in known} | (set(window[-2:]) if revise_recent else set()), reverse=True)
        for i, day in enumerate(todo):
            self.progress(f'补采日成交额 {i+1}/{len(todo)} · {day}')
            def turnover(day=day):
                row = self.feed.turnover(day)
                self.check()
                if row['day'] != day:
                    raise ValueError('交易所日期不匹配')
                self.store.save('turnovers', [row])
            self.attempt('turnover', day, turnover)

    def coverage(self, category, window, rows, known, name):
        returned = {r['day'] for r in rows}
        for d in window:
            if d in returned:
                state, message = 'ready', name+' 已保存'
            elif d in known:
                state, message = 'cached', name+' 保留已有记录，本次未提供更新'
            elif returned and d > max(returned):
                state, message = 'pending', name+' 待披露'
            else:
                state, message = 'unavailable', name+' 本次上游未提供，保留缺口'
            self.store.mark(category, d, state, message)
