"""Flash Radio: native live player. Only playback connects to the audio stream."""
import json
import os
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ..app import App
from ..audio import AudioPlayer, Spectrum
from ..util import fit
from ..widgets import button, hbar, MenuItem
from .music import fmt_t

BASE = os.getenv('FLASH_RADIO_URL', 'http://localhost:6868').rstrip('/')


def api(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = Request(BASE + '/api/' + path, data=data, headers={'Content-Type': 'application/json'})
    try:
        with urlopen(req, timeout=5) as response:
            return json.load(response)
    except HTTPError as exc:
        if exc.code in (400, 409):
            raise ValueError(json.load(exc).get('error', str(exc))) from exc
        raise


class FlashRadio(App):
    name = 'flashradio'
    title = 'Flash Radio'
    icon = ')))'
    size = (80, 31)
    min_size = (50, 25)
    single = True

    def __init__(self, wm, win, **kw):
        super().__init__(wm, win)
        self.state = {}
        self.genres = []
        self.pending = {}
        self.models = []
        self.refresh_models = 0
        self.en = wm.cfg.get('flash_language', 'de') == 'en'
        self.error = ''
        self.busy = False
        self.listening = False
        self.retry = 0
        self.stamp = 0
        self.spec = Spectrum(20)
        self.levels = [0.] * 20
        self.player = AudioPlayer(wm, self, on_end=self.ended, on_error=self.ended)
        self.fetch()
        self.every(3, self.fetch)
        self.every(.125, self.tick)

    def tr(self, de, en):
        return en if self.en else de

    def settings(self):
        return {**self.state.get('settings', {}), **self.pending}

    def fetch(self, action='state'):
        if self.busy:
            if action != 'state':
                self.wm.toast(self.tr('Bitte erneut versuchen.', 'Please try again.'))
            return
        self.busy = True
        selected = self.pending.copy()
        refresh = time.monotonic() >= self.refresh_models

        def work():
            genres = self.genres or [g['name'] for g in api('genres')]
            models = api('models') if refresh else self.models
            if action == 'apply':
                state = api('settings', selected)
            elif action == 'skip':
                state = api('skip', {})
            else:
                state = api('state')
            return genres, state, models

        def done(result):
            self.genres, self.state, self.models = result
            if refresh:
                self.refresh_models = time.monotonic() + 90
            self.stamp = time.monotonic()
            self.busy = False
            self.error = ''
            self.pending = {k:v for k,v in self.pending.items() if self.state['settings'].get(k) != v}
            self.invalidate()

        def failed(exc):
            self.busy = False
            self.error = str(exc)
            self.invalidate()
        self.thread(work, done, failed)

    def ended(self, msg=''):
        if msg:
            self.wm.toast(msg, 'red')
        self.retry = time.monotonic() + 5
        self.invalidate()

    def connect(self):
        if not self.player.play(BASE + '/stream.mp3'):
            self.wm.toast(self.player.error, 'red')
            self.listening = False
        self.invalidate()

    def tick(self):
        if self.player.playing:
            self.levels = self.player.levels(self.spec)
            self.invalidate()
        elif self.listening and time.monotonic() >= self.retry:
            self.connect()

    def on_close(self):
        self.listening = False
        self.player.stop()
        return True

    def proc_info(self):
        return 'live' if self.player.playing else ''

    def change(self, field, value):
        if self.state.get('settings', {}).get(field) == value:
            self.pending.pop(field, None)
        else:
            self.pending[field] = value
        self.invalidate()

    def menu(self, field, title, choices, start=0):
        count = min(14, max(3, self.wm.h-6))
        value = self.settings().get(field)
        def page(offset):
            return lambda: self.menu(field, title, choices, offset)
        items = [MenuItem(fit(name, min(50, self.wm.w-9)).rstrip(),
                          lambda k=k: self.change(field, k), checked=value == k)
                 for k, name in choices[start:start+count]]
        if start:
            items.insert(0, MenuItem('<<', page(start-count)))
        if start+count < len(choices):
            items.append(MenuItem('>>', page(start+count)))
        if items:
            self.wm.menu(items, self.win.x+3, self.win.y+3, title=title)

    def on_click(self, key, ev):
        settings = self.settings()
        if key == 'play':
            self.listening = not self.listening
            if self.listening:
                self.connect()
            else:
                self.player.stop()
                self.levels = [0.] * 20
        elif key in ('+', '-'):
            self.player.volume = min(1., max(0., round(self.player.volume + (.1 if key == '+' else -.1), 1)))
        elif key in ('left', 'right') and self.genres:
            current = settings['genre']
            i = self.genres.index(current) if current in self.genres else 0
            self.change('genre', self.genres[(i + (1 if key == 'right' else -1)) % len(self.genres)])
        elif key == 'lang':
            self.en = not self.en
            self.wm.cfg['flash_language'] = 'en' if self.en else 'de'
            self.wm.cfg.save()
        elif key == 'model':
            self.menu(key, 'OpenCode', [(m['id'], m['name']+' / '+m['id'].split('/')[0]) for m in self.models])
        elif key == 'tts':
            voices = self.state.get('voices') or {'piper': 'Piper'}
            self.menu(key, self.tr('Sprachmodell','Speech model'), list(voices.items()))
        elif key == 'genre':
            self.menu(key, 'Genre', [(g, self.genre_label(g)) for g in self.genres])
        elif key == 'vocals':
            self.menu(key, self.tr('Gesang','Vocals'), [('auto','Auto'), ('instrumental','Instrumental'),
                                                       ('de',self.tr('Deutsch','German')), ('en',self.tr('Englisch','English'))])
        elif key == 'length':
            self.menu(key, self.tr('Laenge','Length'), [(None,'Auto')]+[(s,fmt_t(s)) for s in (90,120,180,240,300,420)])
        elif key == 'bpm':
            def tempo(value):
                if not value.strip() or value == '0':
                    self.change('bpm', None)
                elif value.isdecimal() and 40 <= int(value) <= 220:
                    self.change('bpm', int(value))
                else:
                    self.wm.toast('BPM: 40-220')
            self.wm.prompt('Tempo', 'BPM 40-220 (0 = Auto)', str(settings.get('bpm') or 0), tempo, parent=self.win)
        elif key == 'extra':
            self.wm.prompt('Flash Radio', 'Prompt', settings.get('extra',''),
                           lambda text:self.change('extra',text.strip()[:600]), parent=self.win)
        elif key in ('less','more'):
            self.change('variance', max(0,min(100,settings.get('variance',35)+(5 if key=='more' else -5))))
        elif isinstance(key, tuple) and key[0]=='variance':
            self.change('variance', max(0,min(100,round(100*(ev.x-13)/(key[1]-1)))))
        elif key == 'apply' and self.pending:
            self.fetch('apply')
        elif key == 'skip' and self.state.get('current'):
            self.fetch('skip')
        self.invalidate()

    def genre_label(self, g):
        if self.en:
            return {'Zufall':'Shuffle','Frei (nur eigener Prompt)':'Custom prompt only','Frei':'Custom'}.get(g,g)
        return g

    def on_mouse(self, ev):
        if ev.kind == 'drag' and isinstance(self.pressed, tuple) and self.pressed[0]=='variance':
            self.on_click(self.pressed, ev)
            return True
        return super().on_mouse(ev)

    def on_key(self, ev):
        action = {' ': 'play', 'n': 'skip', 'enter': 'apply', 'left': 'left',
                  'up':'more', 'down':'less', 'm':'model', 's':'tts', 'g':'genre', 'l':'lang',
                  'p':'extra', 'v':'vocals', 'b':'bpm', 'd':'length',
                  'right': 'right', '+': '+', '-': '-', '=': '+'}.get(ev.key)
        if not action:
            return False
        self.on_click(action, ev)
        return True

    def draw(self, cv, focused):
        th, w, h = self.th, cv.w, cv.h
        s = self.state
        cur = s.get('current') or {}
        active = self.genre_label(s.get('settings', {}).get('genre', ''))
        form = self.settings()
        tr = self.tr
        queue = s.get('queue', [])
        status = 'LIVE' if self.player.playing else 'RECONNECT' if self.listening else 'STOP'
        cv.fill(0, 0, w, 1, th.c('on_accent', 'accent'))
        cv.put(1, 0, '))) FLASH RADIO  /  BERLIN', th.c('on_accent', 'accent', 1))
        button(self,cv,w-18,0,'EN' if self.en else 'DE','lang')
        cv.put(w-12, 0, status.rjust(10), th.c('on_accent', 'accent'))
        title = 'Flash News' if self.en and cur.get('bulletin') else cur.get('title')
        cv.put(2, 2, fit(title or active or tr('Verbinde ...','Connecting ...'), w-4), th.c('bright', 'win', 1))
        info = self.genre_label(cur.get('genre')) or (tr('Leertaste startet den Sender','Press Space to start') if not s.get('on') else tr(s.get('status',''),'Preparing music ...'))
        if cur.get('bpm'):
            info += '  /  %s BPM' % cur['bpm']
        cv.put(2, 3, fit(info, w-4), th.c('accent2', 'win'))
        rows = min(7, h-23)
        cv.fill(2, 5, w-4, rows, th.c('dim', 'raised'))
        for i, level in enumerate(self.levels):
            a, b = 2+i*(w-4)//20, 2+(i+1)*(w-4)//20
            for j in range(min(rows, int(level*rows+.5))):
                cv.fill(a, 4+rows-j, b-a-1, 1, th.c('win', 'accent2' if j*4 >= rows*3 else 'accent'))
        y = 5+rows
        dur = cur.get('duration', 0)
        lag = s.get('lag', 0) if self.listening else 0
        pos = max(0, min(dur, cur.get('position', 0) + time.monotonic()-self.stamp-lag))
        cv.put(2, y, fmt_t(pos), th.c('text', 'win'))
        hbar(cv, 9, y, w-18, pos/dur if dur else 0, th, bg='field')
        cv.put(w-7, y, fmt_t(dur), th.c('dim', 'win'))
        button(self, cv, 2, y+2, 'Stop' if self.listening else 'Play', 'play', primary=True)
        button(self, cv, 10, y+2, tr('Weiter','Next'), 'skip', enabled=bool(cur and any(t['status']=='bereit' for t in queue)))
        button(self, cv, w-19, y+2, '-', '-')
        cv.put(w-14, y+2, 'Vol %3d%%' % round(self.player.volume*100), th.c('text', 'win'))
        button(self, cv, w-5, y+2, '+', '+')
        button(self, cv, 2, y+4, '<', 'left')
        button(self,cv,6,y+4,fit(self.genre_label(form.get('genre','')),w-24),'genre',primary='genre' in self.pending)
        button(self, cv, w-15, y+4, '>', 'right')
        button(self, cv, w-11, y+4, tr('Setzen','Apply'), 'apply', enabled=bool(self.pending), active=bool(self.pending))
        model = form.get('model','')
        button(self,cv,2,y+6,fit('LLM   '+model+'  v',w-26),'model',primary='model' in self.pending)
        tts = (s.get('voices') or {}).get(form.get('tts','piper'), form.get('tts','piper')).split(' / ')[0].split(' · ')[0]
        button(self,cv,w-21,y+6,fit('TTS '+tts+' v',18),'tts',primary='tts' in self.pending)
        val = form.get('variance',35)
        cv.put(2,y+8,tr('Varianz','Variation'),th.c('text','win'))
        hbar(cv,13,y+8,w-24,val/100,th,bg='field')
        self.zone(13,y+8,w-24,1,('variance',w-24))
        cv.put(w-9,y+8,'%3d %%'%val,th.c('accent','win'))
        button(self,cv,2,y+10,tr('Gesang ','Vocals ')+str(form.get('vocals','auto')), 'vocals')
        button(self,cv,23,y+10,'BPM '+str(form.get('bpm') or 'Auto'), 'bpm')
        button(self,cv,34,y+10,tr('Zeit ','Time ')+(fmt_t(form['length']) if form.get('length') else 'Auto'),'length')
        button(self,cv,2,y+12,fit('Prompt: '+(form.get('extra') or '-'),w-6),'extra')
        cv.put(2, y+14, fit(tr('DANACH  /  %s Hoerer','UP NEXT  /  %s listeners') % s.get('listeners', 0), w-4), th.c('accent', 'win'))
        for i, t in enumerate(queue[:h-y-17]):
            detail = fmt_t(t['duration']) if t['status']=='bereit' else tr(t['status'],'in production')
            label = 'Flash News' if self.en and t['bulletin'] else t['title'] or self.genre_label(t['genre'])
            cv.put(2, y+15+i, fit(label, w-18) + fit(detail, 14, 'right'), th.c('text','win'))
        summary = 'Studio ready' if s.get('on') else 'Standby'
        if s.get('news'):
            summary = 'Newsroom: retry scheduled' if s.get('news_retry') else 'Preparing news'
        line = self.error or s.get('error') or tr(s.get('news') or s.get('status') or '...', summary)
        cv.put(2, h-2, fit(line, w-4), th.c('dim', 'win'))
        cv.put(0, h-1, fit(' Space:Play  G:Genre  M:LLM  S:TTS  L:DE/EN  Enter:OK  +/-:Vol  N:Skip  P:Prompt', w), th.c('text', 'raised'))


APP = FlashRadio
