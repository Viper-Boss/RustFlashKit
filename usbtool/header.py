# SPDX-License-Identifier: GPL-3.0-only
"""Desktop navigation, toolbar and persistent task feedback."""
import tkinter as tk
from tkinter import ttk

from PIL import ImageTk

from . import __version__, art, theme as t
from .theme import px

PAGES = {
    'home': ('设备总览', '本地工作台'),
    'health': ('逐机体检', '读取两遍 eMMC 用户区，按实物编号保留历史'),
    'flash': ('系统刷写', '先核对签名、机型和备份，再分阶段写入'),
    'backup': ('分区备份', '读取主备 GPT，按分区或整盘备份'),
    'dry': ('刷写演练', '离线核对备份、镜像与目标分区'),
    'life': ('芯片寿命', '查询 eMMC 报告的寿命估计和保留块状态'),
    'wifi': ('USB 配网', '正常开机后，设置管理员并连接 Wi-Fi'),
    'settings': ('连接设置', '检查 9008 端口与 Firehose 加载器'),
}
STATES = {
    'idle': ('就绪', t.MUTED),
    'busy': ('任务进行中，请保持连接', t.ACCENT),
    'happy': ('操作完成', t.OK),
    'worried': ('需要核对，请查看操作日志', t.WARN),
    'wifi': ('已核对设备，可登录并选择网络', t.OK),
}


class Pages(ttk.Frame):
    """Notebook-compatible stack. Only the selected page is in the geometry manager."""

    def __init__(self, parent, title):
        super().__init__(parent, style='Page.TFrame')
        self.title, self.current = title, None
        self.pages, self.buttons = {}, {}

    def add(self, frame, text=None, *, key=None):
        key = key or {'一键刷机': 'flash', 'USB 首次设置 / Wi-Fi': 'wifi'}[text]
        if key not in ('home', 'health'):
            frame.configure(style='Panel.TFrame', padding=px(20))
        self.pages[key] = frame

    def select(self, key):
        if key == self.current or key not in self.pages:
            return
        if self.current is not None:
            self.pages[self.current].pack_forget()
            self.buttons[self.current].config(style='Nav.TButton', image=t.icon(self, self.current, t.NAV, 19))
        self.current = key
        self.title.config(text=PAGES[key][0])
        self.buttons[key].config(style='Selected.Nav.TButton', image=t.icon(self, key, t.CARD, 19))
        self.pages[key].pack(fill='both', expand=True)


def sidebar(root):
    side = ttk.Frame(root, width=px(200), style='Side.TFrame')
    side.pack(side='left', fill='y')
    side.pack_propagate(False)
    root._app_icon = ImageTk.PhotoImage(art.brand(64), master=root)
    root.iconphoto(True, root._app_icon)
    logo = t.photo(root, 'logo', lambda: art.brand(px(36)))
    ttk.Label(side, image=logo, compound='left', text='  RustFlashKit', font=t.font(20, True, True),
              background=t.HEADER, foreground='white').pack(anchor='w', padx=px(19), pady=(px(25), px(29)))
    return side


def nav_buttons(side, pages, app):
    def label(text):
        ttk.Label(side, text=text, style='Side.TLabel', font=t.font(12, True), foreground='#8498BA').pack(
            anchor='w', padx=px(29), pady=(px(7), px(9)))

    def add(key):
        button = ttk.Button(side, text='   ' + PAGES[key][0], image=t.icon(side, key, t.NAV, 19), compound='left',
                            style='Nav.TButton', command=lambda: pages.select(key))
        button.pack(fill='x', padx=px(14), pady=px(2))
        pages.buttons[key] = button

    label('工作台')
    for key in ('home', 'health', 'flash'):
        add(key)
    tk.Frame(side, bg='#263755', height=1).pack(fill='x', padx=px(24), pady=(px(19), px(12)))
    label('设备工具')
    for key in ('backup', 'dry', 'life', 'wifi'):
        add(key)
    footer = ttk.Frame(side, style='Side.TFrame')
    footer.pack(side='bottom', fill='x', pady=(0, px(18)))
    ttk.Label(footer, style='Side.TLabel', text='RustSimHub   /   v'+__version__,
              foreground='#91A4C5', font=t.font(12, False, True)).pack(anchor='w', padx=px(25), side='bottom')
    tk.Frame(footer, bg='#263755', height=1).pack(fill='x', padx=px(24), pady=px(14), side='bottom')
    key = 'settings'
    pages.buttons[key] = ttk.Button(footer, text='   连接设置', image=t.icon(side, key, t.NAV, 19), compound='left',
                                    style='Nav.TButton', command=lambda: pages.select('settings'))
    pages.buttons[key].pack(fill='x', padx=px(14))
    for n, key in enumerate(PAGES, 1):
        app.root.bind(f'<Control-Key-{n}>', lambda _, page=key: pages.select(page))


class Banner:
    def __init__(self, app):
        root = app.root
        self.state = 'idle'
        self.message = '就绪'
        main = ttk.Frame(root, style='Page.TFrame')
        main.pack(fill='both', expand=True)
        bar = ttk.Frame(main, style='Page.TFrame')
        bar.pack(fill='x', padx=px(28), pady=(px(19), px(15)))
        self.title = ttk.Label(bar, style='PageTitle.TLabel')
        self.title.pack(side='left')
        t.icon_button(bar, '检测设备', 'refresh', app.detect, 'Quiet.TButton').pack(side='right')
        tk.Frame(bar, width=1, height=px(18), bg=t.BORDER).pack(side='right', padx=px(7))
        self.connection = ttk.Label(bar, style='Caption.TLabel', text='9008 未检测', font=t.font(13))
        self.connection.pack(side='right', padx=px(8))
        self.dot = tk.Canvas(bar, width=px(10), height=px(10), highlightthickness=0, bg=t.BG)
        self.dot.pack(side='right')
        self.color = self.dot.create_oval(1, 1, px(9), px(9), fill='#9BADCA', width=0)

        bottom = ttk.Frame(main, padding=(px(27), px(5)))
        bottom.pack(side='bottom', fill='x')
        tk.Frame(main, height=1, bg=t.BORDER).pack(side='bottom', fill='x')
        t.icon_button(bottom, '操作日志', 'log', app.show_logs, 'TButton').pack(side='right')
        app.cancel_button = ttk.Button(bottom, text='取消任务', command=app.cancel)
        app.progress = ttk.Progressbar(bottom, maximum=1000, length=px(150), style='Accent.Horizontal.TProgressbar')
        app.status = self.status = ttk.Label(bottom, text='就绪', style='Muted.TLabel')
        self.status.pack(side='left', fill='x', expand=True)
        self.pages = Pages(main, self.title)
        self.pages.pack(fill='both', expand=True, padx=px(28), pady=(0, px(20)))

    def devices(self, devices, failed=False):
        color, msg = '#94A4BD', '未连接 9008'
        if failed:
            color, msg = t.WARN, '枚举异常'
        elif len(devices) > 1:
            color, msg = t.WARN, f'发现 {len(devices)} 台，请只接一台'
        elif devices:
            dev = devices[0]
            color, msg = t.OK, ('USB' if dev['mode'] == 'usb' else '串口') + '  ·  ' + dev['port']
        self.connection.config(text=msg)
        self.dot.itemconfigure(self.color, fill=color)

    def say(self, state, message=None):
        self.state = state if state in STATES else 'idle'
        text, color = STATES[self.state]
        self.message = message or text
        self.status.config(text=self.message, foreground=color)
