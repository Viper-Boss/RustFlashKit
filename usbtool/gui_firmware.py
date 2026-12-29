# SPDX-License-Identifier: GPL-3.0-only
"""Keep application upgrades out of the partition writer."""
from pathlib import Path
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

from . import edge, firmware, theme
from .theme import px


class FirmwareDialog:
    def __init__(self, app, path=None):
        self.app = app
        self.package = None
        self.pending = False
        self.checked_session = None
        self.allowed = list(firmware.PCB)
        w = self.window = tk.Toplevel(app.root)
        w.withdraw()
        w.title('RustFlashKit  ·  双机型固件')
        w.transient(app.root)
        w.resizable(False, False)
        w.protocol('WM_DELETE_WINDOW', self.close)
        w.bind('<Escape>', self.close)
        body = ttk.Frame(w, padding=px(22))
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='RustSimHub    /    固件中心', style='Title.TLabel').pack(anchor='w')
        ttk.Label(body, text='先确认当前系统。这里仅核对和导出文件，不写入设备。',
                  style='Muted.TLabel').pack(anchor='w', pady=(px(4), px(12)))
        box = ttk.LabelFrame(body, text='  已安装 RustSimHub   ·   1.235 升级  ', padding=px(12))
        box.pack(fill='x')
        ttk.Label(box, text='ARM64   /   数据库版本 6   /   UFI001C 4 GB 或 UFI003 V02 4、8 GB',
                  style='Muted.TLabel').pack(anchor='w')
        row = ttk.Frame(box)
        row.pack(fill='x', pady=px(8))
        ttk.Button(row, text='下载双机型包', command=lambda: webbrowser.open(firmware.DOWNLOAD)).pack(side='left')
        self.pick = ttk.Button(row, text='选择 .rshbundle', command=self.choose)
        self.pick.pack(side='left', padx=px(6))
        self.read = ttk.Button(row, text='读取已登录设备', command=self.read_device)
        self.read.pack(side='left')
        self.pcb = tk.StringVar()
        row = ttk.Frame(box)
        row.pack(fill='x')
        ttk.Label(row, text='核对电路板丝印').pack(side='left')
        self.selector = ttk.Combobox(row, textvariable=self.pcb, values=self.allowed,
                                     state='readonly', width=20)
        self.selector.pack(side='left', padx=px(8))
        self.selector.bind('<<ComboboxSelected>>', lambda _: self.refresh())
        self.save = ttk.Button(row, text='导出升级文件', style='Accent.TButton', command=self.export)
        self.save.pack(side='right')
        self.device_note = ttk.Label(box, text='离线时手动选择完整板号。设备树型号只能辅助核对。',
                                     style='Muted.TLabel', wraplength=px(520))
        self.device_note.pack(anchor='w', pady=(px(8), 0))
        box = ttk.LabelFrame(body, text='  原厂系统   ·   9008 初装  ', padding=px(12))
        box.pack(fill='x', pady=px(12))
        ttk.Label(box, text='UFI001C V01 4 GB 可核验 131 预览包，写入需使用配套 A/B 工具。\n'
                            'UFI003 尚无公开整机包。已有 A/B 系统请勿重新初装。',
                  style='Muted.TLabel').pack(anchor='w')
        row = ttk.Frame(box)
        row.pack(fill='x', pady=(px(8), 0))
        ttk.Button(row, text='查看初装包与专用工具',
                   command=lambda: webbrowser.open(firmware.INSTALL_PAGE)).pack(side='left')
        self.install = ttk.Button(row, text='核验 131 初装包', command=lambda: self.choose(True))
        self.install.pack(side='left', padx=px(6))
        self.message = tk.StringVar(value='请先选择固件。已安装 1.235 或更高版本的设备无需重复升级。')
        self.status = tk.Label(body, textvariable=self.message, bg=theme.ACCENT_SOFT, fg=theme.ACCENT,
                               font=theme.font(13), anchor='w', justify='left', wraplength=px(510),
                               padx=px(10), pady=px(8), height=3)
        self.status.pack(fill='x')
        actions = ttk.Frame(body)
        actions.pack(fill='x', pady=(px(10), 0))
        self.open_page = ttk.Button(actions, text='打开 USB 升级页', command=self.visit)
        self.open_page.pack(side='left')
        ttk.Button(actions, text='关闭', command=self.close).pack(side='right')
        self.refresh()
        w.update_idletasks()
        x = app.root.winfo_rootx() + (app.root.winfo_width() - w.winfo_reqwidth()) // 2
        y = app.root.winfo_rooty() + (app.root.winfo_height() - w.winfo_reqheight()) // 2
        w.geometry(f'+{max(0,x)}+{max(0,y)}')
        w.deiconify()
        w.grab_set()
        if path:
            self.load(path)

    def close(self, *_):
        if not self.pending:
            self.window.destroy()

    def refresh(self):
        for button in (self.pick, self.install, self.read):
            button.config(state='disabled' if self.pending else 'normal')
        self.selector.config(values=self.allowed, state='disabled' if self.pending else 'readonly')
        ok = self.package and self.pcb.get() in self.allowed and not self.pending
        self.open_page.config(state='normal' if self.checked_session and not self.pending else 'disabled')
        self.save.config(state='normal' if ok else 'disabled')

    def work(self, label, run, done):
        if self.pending:
            return
        self.pending = True
        self.status.config(fg=theme.ACCENT)
        self.message.set(label)
        self.refresh()

        def finish(result, error):
            self.pending = False
            if error:
                self.status.config(fg=theme.DANGER)
                self.message.set(error)
            else:
                done(result)
            self.refresh()

        def task():
            try:
                result = run()
            except Exception as err:
                self.window.after(0, finish, None, str(err) or '操作未完成')
            else:
                self.window.after(0, finish, result, None)
        threading.Thread(target=task, daemon=True).start()

    def choose(self, install=False):
        path = filedialog.askopenfilename(parent=self.window,
            filetypes=[('RustSimHub', '*.rshpack' if install else '*.rshbundle')])
        if path:
            self.load(path)

    def load(self, path):
        self.package = None

        def ready(message):
            if Path(path).suffix.lower() == '.rshbundle':
                self.package = path
            self.message.set(message)
        self.work('正在核对官方摘要、签名和所有载荷…', lambda: firmware.verify(path), ready)

    def read_device(self):
        session = self.app.wifi_tab.session
        self.checked_session = None
        self.pcb.set('')
        self.allowed = []
        self.device_note.config(text='未完成设备核对。离线导出请关闭窗口后重新打开。')
        if not session or not session.token:
            self.message.set('请先在「USB 配网」核对设备并登录，再回来读取板型。')
            self.refresh()
            return

        def query():
            if (session.transport.host, session.transport.port) != edge.split_address(edge.DEFAULT_ADDRESS):
                raise ValueError('请从 USB 默认地址登录，避免读取其他网络设备。')
            return firmware.device_hint(session.system_status())

        def ready(result):
            if session is not self.app.wifi_tab.session:
                self.message.set('设备会话发生变化，请重新核对。')
                return
            self.checked_session = session
            board, epoch = result
            self.allowed = [k for k, v in firmware.PCB.items() if v == board]
            self.device_note.config(text=f'设备报告版本号 {epoch}。请核对实物是否为 {self.allowed[0]}。')
            self.message.set('已按设备树型号筛选。请核对完整板号、容量、数据库版本和升级条件。')
        self.work('正在读取设备状态…', query, ready)

    def visit(self):
        session = self.checked_session
        if not session or session is not self.app.wifi_tab.session or not session.token:
            self.message.set('请重新读取已登录设备并核对身份。')
            return
        if messagebox.askokcancel('核对 USB 设备',
                f'浏览器需单独登录。请先核对证书 SHA256，指纹不一致时停止。\n{session.transport.cert_sha256}',
                parent=self.window):
            webbrowser.open('https://10.55.0.2:8443/classic?view=settings/2')

    def export(self):
        if self.pending or not self.package or self.pcb.get() not in self.allowed:
            return
        directory = filedialog.askdirectory(parent=self.window, mustexist=True)
        if not directory:
            return
        board = firmware.PCB[self.pcb.get()]

        def done(path):
            self.message.set(f'已导出 {path.name}。请在设备网页的固件更新页选择该文件，核对预览后再确认。')
        self.work('正在复验并导出…', lambda: firmware.export(self.package, board, directory), done)
