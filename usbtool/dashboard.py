# SPDX-License-Identifier: GPL-3.0-only
"""Fleet overview and local inspection history, with no live USB I/O."""
import datetime
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageTk

from . import art, fleet, health, theme as t
from .theme import px

COLORS = {
    'read_stable': (t.OK, '#E1F8EF', 'check'),
    'read_mismatch': ('#BB500C', '#FFF1E2', 'alert'),
    'incomplete': ('#63738C', '#EDF1F6', 'clock'),
    'needs_review': ('#8547B3', '#F4EAFF', 'help'),
}


def local_date(iso, short=False):
    return datetime.datetime.fromisoformat(iso).astimezone().strftime('%m-%d  %H:%M' if short else '%Y-%m-%d  %H:%M')


def capacity(size):
    return f'{size/(1 << 30):.2f} GiB' if size else '—'


def elapsed(seconds):
    seconds = round(seconds)
    return f'{seconds//60:02}:{seconds%60:02}' if seconds else '—'


def _badge(parent, status):
    fg, bg, _ = COLORS[status]
    size = px(98), px(25)

    def draw():
        w, h = (n*3 for n in size)
        image = Image.new('RGBA', (w, h))
        p = ImageDraw.Draw(image)
        p.rounded_rectangle((0, 0, w-1, h-1), radius=h//2, fill=bg)
        r = px(3)*3
        x, y = px(15)*3, h//2
        p.ellipse((x-r, y-r, x+r, y+r), fill=fg)
        return image.resize(size, Image.Resampling.LANCZOS)
    return t.photo(parent, ('badge', status), draw)


class History(ttk.Frame):
    """A virtualized list. Render only the rows actually visible at the current size."""
    def __init__(self, parent, choose, compact=False):
        super().__init__(parent)
        self.choose, self.compact, self.rows = choose, compact, []
        self.selected, self.top = -1, 0
        self.line = px(42 if compact else 49)
        self.head = tk.Canvas(self, height=px(35), bg='#F6F8FC', highlightthickness=0)
        self.head.pack(fill='x')
        self.body = tk.Canvas(self, height=px(124), bg=t.CARD, highlightthickness=0, takefocus=True, cursor='hand2')
        self.bar = ttk.Scrollbar(self, command=self.scroll)
        self.body.pack(side='left', fill='both', expand=True)
        self.body.bind('<Configure>', lambda _: self.draw())
        self.body.bind('<MouseWheel>', lambda e: self.scroll('scroll', -1 if e.delta > 0 else 1, 'units'))
        self.body.bind('<Button-4>', lambda _: self.scroll('scroll', -1, 'units'))
        self.body.bind('<Button-5>', lambda _: self.scroll('scroll', 1, 'units'))
        self.body.bind('<Button-1>', self.click)
        self.body.bind('<Return>', lambda _: self.open())
        self.body.bind('<FocusIn>', lambda _: self.move(0))
        self.body.bind('<Up>', lambda _: self.move(-1))
        self.body.bind('<Down>', lambda _: self.move(1))
        self.body.bind('<Motion>', self.hover)
        self.body.bind('<Leave>', lambda _: self.highlight(-1))

    def set_rows(self, rows):
        self.rows, self.selected, self.top = rows, -1, 0
        self.draw()

    def highlight(self, index):
        if self.selected != index:
            self.selected = index
            self.draw()

    def hover(self, event):
        index = self.top+event.y//self.line
        self.highlight(index if index < min(len(self.rows), self.top+self.visible()) else -1)

    def move(self, delta):
        if self.rows:
            row = min(len(self.rows)-1, max(0, self.selected+delta))
            self.top = max(0, min(row, max(self.top, row-self.visible()+1)))
            self.highlight(row)

    def click(self, event):
        self.body.focus_set()
        self.hover(event)
        self.open()

    def open(self):
        if 0 <= self.selected < len(self.rows):
            self.choose(self.rows[self.selected])

    def visible(self):
        return max(1, self.body.winfo_height()//self.line)

    def scroll(self, kind, value, unit=None):
        if kind == 'moveto':
            self.top = round(float(value)*len(self.rows))
        else:
            self.top += int(value)*(self.visible() if unit == 'pages' else 1)
        self.selected = -1
        self.draw()

    def draw(self):
        n, visible = len(self.rows), self.visible()
        self.top = min(max(0, self.top), max(0, n-visible))
        if n > visible:
            if not self.bar.winfo_manager():
                self.bar.pack(side='right', fill='y')
            self.bar.set(self.top/n, min(1, (self.top+visible)/n))
        elif self.bar.winfo_manager():
            self.bar.pack_forget()
        w = self.body.winfo_width()
        if w < 100:
            return
        self.head.delete('all')
        canvas = self.body
        canvas.delete('all')
        cols = (('实物编号', .025), ('型号标签', .210), ('用户区容量', .355), ('检测时间', .505),
                ('体检结果', .724), ('差异块', .880))
        for name, anchor in cols:
            self.head.create_text(round(w*anchor), px(17), anchor='w', text=name, fill=t.MUTED, font=t.font(13))
        if not n:
            canvas.create_image(w//2, px(35), image=t.icon(self, 'health', '#89A6EC', 30))
            canvas.create_text(w//2, px(72), text='暂无匹配记录，完成体检后会保存在本机', font=t.font(), fill=t.MUTED)
            return
        for row_idx in range(self.top, min(n, self.top+visible)):
            row = self.rows[row_idx]
            y = (row_idx-self.top)*self.line
            mid = y+self.line//2
            active = self.selected == row_idx
            if active:
                canvas.create_rectangle(0, y, w, y+self.line, fill='#F3F7FF', outline='')
            canvas.create_line(px(12), y+self.line-1, w-px(12), y+self.line-1, fill='#EBF0F6')
            label = row['label'] if len(row['label']) < 14 else row['label'][:11]+'…'
            values = (label, row['family'] or '未识别', capacity(row['disk_bytes']),
                      local_date(row['created'], w < px(760)), None,
                      str(row['mismatch_count']) if row['completed_passes'] == 2 else '—')
            for j, (value, (_, frac)) in enumerate(zip(values, cols)):
                x = round(w*frac)
                if j == 4:
                    status = row['status']
                    canvas.create_image(x-px(7), mid, image=_badge(self, status), anchor='w')
                    canvas.create_text(x+px(49), mid, text=fleet.STATUS_TEXT[status], font=t.font(12),
                                       fill=COLORS[status][0])
                else:
                    canvas.create_text(x, mid, anchor='w', text=value, font=t.font(14 if j in (0, 1) else 13, j == 0),
                                       fill=(t.ACCENT if active else t.TEXT) if j < 3 else t.MUTED)
            canvas.create_image(w-px(16), mid, image=t.icon(self, 'right', t.ACCENT if active else '#93A4BE', 15))


class Dashboard:
    def __init__(self, tabs, app):
        self.app, self.tabs = app, tabs
        self.frame = page = ttk.Frame(tabs, style='Page.TFrame')
        tabs.add(page, key='home')
        self.hero = tk.Canvas(page, bg=t.BG, height=px(192), highlightthickness=0)
        self.hero.pack(fill='x')
        self.hero.bind('<Configure>', self.render_hero)
        self.hero_title = self.hero.create_text(px(31), px(48), text='连接你的随身 Wi-Fi', font=t.font(25, True),
                                                 anchor='w', fill='#10264D')
        self.hero_subtitle = self.hero.create_text(px(31), px(89), text='', font=t.font(14), anchor='w', fill='#41587D')
        self.primary = t.icon_button(self.hero, '逐机体检', 'health', lambda: tabs.select('health'), 'Accent.TButton')
        self.secondary = t.icon_button(self.hero, '连接指南', 'help', lambda: tabs.select('settings'))
        self.hero.create_window(px(31), px(129), anchor='nw', window=self.primary)
        self.hero.create_window(px(161), px(129), anchor='nw', window=self.secondary)
        self.set_devices([])
        strip = ttk.Frame(page, style='Page.TFrame')
        strip.pack(fill='x', pady=px(16))
        self.metrics = []
        for i, (caption, glyph, fg, bg) in enumerate([
                ('检测编号', 'list', t.ACCENT, '#E9F0FF'), ('读取一致', 'check', t.OK, '#DFF7F0'),
                ('读取差异', 'alert', '#C45C12', '#FFF0E0'), ('待核对 / 未完成', 'clock', '#7751CE', '#F1ECFF')]):
            strip.columnconfigure(i, weight=1, uniform='stat')
            tile = ttk.Frame(strip, style='Panel.TFrame', padding=(px(11), px(11)))
            tile.grid(row=0, column=i, padx=(px(6) if i else 0, px(6) if i < 3 else 0), sticky='nsew')
            roundel = tk.Canvas(tile, width=px(42), height=px(42), bg=t.CARD, highlightthickness=0)
            roundel.create_oval(0, 0, px(42), px(42), fill=bg, outline='')
            roundel.create_image(px(21), px(21), image=t.icon(tile, glyph, fg, 22))
            roundel.pack(side='left', padx=(0, px(8)))
            group = ttk.Frame(tile)
            group.pack(side='left')
            ttk.Label(group, style='Muted.TLabel', text=caption, font=t.font(12 if i == 3 else 13)).pack(anchor='w')
            value = ttk.Label(group, font=t.font(24, True, True), text='0')
            value.pack(anchor='w')
            self.metrics.append(value)
        panel = ttk.Frame(page, style='Panel.TFrame', padding=(px(18), px(10), px(18), px(13)))
        panel.pack(fill='both', expand=True)
        row = ttk.Frame(panel)
        row.pack(fill='x', pady=(px(2), px(10)))
        ttk.Label(row, text='最近体检', style='Title.TLabel').pack(side='left', padx=(px(3), px(12)))
        self.total = ttk.Label(row, style='Muted.TLabel')
        self.total.pack(side='left')
        t.icon_button(row, '全部记录', 'list', lambda: tabs.select('health'), 'Link.TButton').pack(side='right')
        self.table = History(panel, self.details, compact=True)
        self.table.pack(fill='both', expand=True)
        self._build_health(tabs)

    def render_hero(self, event):
        if event.width < 4 or event.height < 4:
            return
        self.hero.delete('picture')
        self.hero_image = ImageTk.PhotoImage(art.hero_art(event.width, event.height), master=self.hero)
        self.hero.create_image(0, 0, anchor='nw', image=self.hero_image, tags='picture')
        self.hero.tag_lower('picture')
        self.hero.itemconfigure(self.hero_subtitle, width=max(px(340), event.width-px(351)))

    def set_devices(self, devices, failed=False):
        title = '连接你的随身 Wi-Fi'
        detail = '按住按键插入 USB，约 3 秒后松开。一次只连接一台设备。'
        if failed:
            title, detail = '端口检测未完成', '请检查连接设置和操作日志，再重新检测。'
        elif len(devices) > 1:
            title, detail = '检测到多台设备', '请只保留要操作的一台 9008 设备，然后重新检测。'
        elif devices:
            d = devices[0]
            title = '已发现 9008 设备'
            detail = ('USB 端口 ' + d['port'] + '。可以开始只读体检，或在分区备份页读取型号。'
                      if d['mode'] == 'usb' else d['port']+' 串口可用于只读检测。系统刷写需要 WinUSB。')
        self.hero.itemconfigure(self.hero_title, text=title)
        self.hero.itemconfigure(self.hero_subtitle, text=detail)

    def _build_health(self, tabs):
        page = ttk.Frame(tabs, style='Page.TFrame')
        tabs.add(page, key='health')
        box = ttk.Frame(page, style='Panel.TFrame', padding=px(20))
        box.pack(fill='x', pady=(0, px(16)))
        ttk.Label(box, text='新建只读体检', style='Title.TLabel').pack(anchor='w')
        ttk.Label(box, text='完整读取用户区两遍，不写入、不重启。复测请沿用实物编号，历史记录会保留。',
                  style='Muted.TLabel').pack(anchor='w', pady=(px(6), px(16)))
        line = ttk.Frame(box)
        line.pack(fill='x')
        self.app.health_label = tk.StringVar()
        self.app.health_batch = tk.StringVar()
        for i, (text, value) in enumerate((('实物编号', self.app.health_label), ('批次（选填）', self.app.health_batch))):
            ttk.Label(line, text=text).grid(row=0, column=i*2, sticky='w', padx=(0, px(8)))
            entry = ttk.Entry(line, textvariable=value, width=8)
            entry.grid(row=0, column=i*2+1, sticky='ew', padx=(0, px(15)))
            line.columnconfigure(i*2+1, weight=1)
        self.wait_btn = ttk.Button(line, text='等待插入', command=self.app.wait_health)
        self.wait_btn.grid(row=0, column=4, padx=(0, px(9)))
        self.start_btn = t.icon_button(line, '开始体检', 'health', self.app.start_health, 'Accent.TButton')
        self.start_btn.grid(row=0, column=5)
        self.hint = ttk.Label(box, style='Muted.TLabel', text='例如 A1、B1。使用 VMware 时，请将 9008 设备连接到主机。')
        self.hint.pack(fill='x', pady=(px(12), 0))
        panel = ttk.Frame(page, style='Panel.TFrame', padding=px(18))
        panel.pack(fill='both', expand=True)
        row = ttk.Frame(panel)
        row.pack(fill='x', pady=(0, px(12)))
        ttk.Label(row, text='体检记录', style='Title.TLabel').pack(side='left')
        self.filter = ttk.Combobox(row, width=11, state='readonly', values=['全部状态', *fleet.STATUS_TEXT.values()])
        self.filter.current(0)
        self.filter.pack(side='left', padx=px(12))
        self.filter.bind('<<ComboboxSelected>>', lambda _: self.filtered())
        t.icon_button(row, '导出 CSV', 'export', self.export).pack(side='right')
        t.icon_button(row, '报告目录', 'folder', lambda: self.app.open_folder(health.reports_dir()),
                      'Link.TButton').pack(side='right', padx=px(8))
        t.icon_button(row, '', 'refresh', self.app.show_health_records, 'Link.TButton').pack(side='right')
        self.footnote = ttk.Label(panel, style='Muted.TLabel')
        self.footnote.pack(side='bottom', anchor='w', pady=(px(12), 0))
        self.history = History(panel, self.details)
        self.history.pack(fill='both', expand=True)

    def update(self, data):
        self.data = data
        counts = data['counts']
        for widget, count in zip(self.metrics, [len(data['rows']), counts['read_stable'], counts['read_mismatch'],
                                                counts['needs_review']+counts['incomplete']]):
            widget.config(text=str(count))
        self.total.config(text=f'{data["reports"]} 份报告 · 每个编号显示最新一次')
        self.table.set_rows(sorted(data['rows'], key=lambda r: datetime.datetime.fromisoformat(r['created']), reverse=True))
        self.filtered()

    def filtered(self):
        f = self.filter.get()
        self.rows = [r for r in self.data['rows'] if f == '全部状态' or fleet.STATUS_TEXT[r['status']] == f]
        self.history.set_rows(self.rows)
        skipped = self.data['skipped']
        text = f'当前 {len(self.rows)} 个编号。点击一行查看历史和差异范围，编号数不等于实物数量。'
        if skipped:
            text += f' 已跳过 {skipped} 份异常报告。'
        self.footnote.config(text=text)

    def export(self):
        if not self.rows:
            messagebox.showinfo('没有可导出的结果', '当前筛选范围没有体检记录。')
            return
        path = filedialog.asksaveasfilename(title='导出当前筛选结果（不含序列号）', defaultextension='.csv',
                                            initialfile=time.strftime('RustFlashKit-体检-%Y%m%d-%H%M%S.csv'),
                                            filetypes=[('CSV 表格', '*.csv')])
        if not path:
            return
        try:
            fleet.export_csv({'rows': self.rows}, path)
        except FileExistsError:
            messagebox.showwarning('文件已存在', '请使用新的文件名，已有文件会保留。')
        except OSError as err:
            messagebox.showerror('导出失败', str(err))
        else:
            self.app.banner.say('happy', f'已导出 {len(self.rows)} 个编号的记录')
            self.app.append_log(f'体检表格已保存到 {path}')

    def details(self, row):
        dialog = tk.Toplevel(self.app.root)
        dialog.title('体检详情 · '+row['label'])
        dialog.transient(self.app.root)
        dialog.geometry(f'{px(700)}x{px(534)}')
        dialog.configure(bg=t.CARD)
        frame = ttk.Frame(dialog, padding=px(23))
        frame.pack(fill='both', expand=True)
        ttk.Label(frame, text=f'{row["label"]}   ·   {fleet.STATUS_TEXT[row["status"]]}',
                  font=t.font(21, True), foreground=COLORS[row['status']][0]).pack(anchor='w')
        info = f'固件标签  {row["family"] or "未识别"}     用户区  {capacity(row["disk_bytes"])}     检测次数  {row["attempts"]}'
        ttk.Label(frame, text=info, style='Muted.TLabel').pack(anchor='w', pady=(px(5), px(15)))
        buttons = ttk.Frame(frame)
        buttons.pack(side='bottom', fill='x', pady=(px(15), 0))
        def fill():
            self.tabs.select('health')
            self.app.health_label.set(row['label'])
            self.app.health_batch.set(row['batch'])
            dialog.destroy()
        ttk.Button(buttons, text='关闭', command=dialog.destroy).pack(side='right')
        ttk.Button(buttons, text='填入编号复测', command=fill, style='Accent.TButton').pack(side='right', padx=px(8))
        text = t.text_widget(frame, wrap='word', height=10)
        scroll = ttk.Scrollbar(frame, command=text.yview)
        text.config(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        text.pack(fill='both', expand=True)
        for warning in row['warnings']:
            text.insert('end', warning+'\n', 'error')
        text.insert('end', '检测历史\n', 'title')
        for item in row['history']:
            gpt = {True: '一致', False: '异常', None: '未核对'}[item['gpt_unchanged']]
            text.insert('end', f'{local_date(item["created"])}    {fleet.STATUS_TEXT[item["status"]]}    '
                        f'{item["completed_passes"]}/2 遍    GPT {gpt}    耗时 {elapsed(item["elapsed_seconds"])}\n')
            if item['mismatch_count']:
                text.insert('end', f'差异 {item["mismatch_count"]} 块    其中 {sum(r["repeated"] for r in item["ranges"])} 块与此前位置相同\n', 'error')
        if row['ranges']:
            text.insert('end', '本次差异范围\n', 'title')
            text.insert('end', '读取块与分区相交，不能据此判定坏扇区、分区损坏或 eMMC 老化。\n')
            for block in row['ranges']:
                end = block['first_sector']+block['sectors']-1
                text.insert('end', f'{"复现  " if block["repeated"] else ""}LBA {block["first_sector"]}–{end}'
                            f'    {"、".join(block["partitions"]) or "未分配区域"}\n')
        text.insert('end', '\n只检查用户区两遍读取的一致性，不能证明写入、开机、无线或其他功能正常。')
        text.config(state='disabled')
        dialog.bind('<Escape>', lambda _: dialog.destroy())
        dialog.grab_set()
