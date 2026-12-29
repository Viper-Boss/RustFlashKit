# SPDX-License-Identifier: GPL-3.0-only
"""tkinter 图形界面。设备操作都交给工作子进程，界面只显示事件。"""
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__, backup, board_id, detect, dryrun, emmc_life, fleet, header, health, paths, policy, theme, worker
from .dashboard import Dashboard
from .gui_flash import FlashTab
from .theme import px
from .gui_wifi import WifiTab
from .edl_link import default_loader, loader_digest

PROBE_TIMEOUT = 300  # 秒；读分区表应在几十秒内完成


class App:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.proc = None
        self.device = None
        self.layout = None
        self.devices = []
        self.running_job = self.wait_job = None
        self.wait_token = 0
        self.last_ports = ()
        self.scan_pending = False
        self.last_result = None
        self.error_reported = False
        self._logs = []
        self.log_window = None
        self.loader = tk.StringVar(value=default_loader() or '')
        self.reset_after = tk.BooleanVar(value=False)
        self.device_var = tk.StringVar()
        theme.apply(root)
        root.title(f'RustFlashKit   ·   RustSimHub USB 工具   {__version__}')
        width = min(px(1184), int(root.winfo_screenwidth()*.95))
        height = min(px(850), int(root.winfo_screenheight()*.90))
        root.geometry(f'{width}x{height}')
        root.minsize(min(width, px(1020)), min(height, px(695)))
        side = header.sidebar(root)
        self.banner = header.Banner(self)
        tabs = self.pages = self.banner.pages
        header.nav_buttons(side, tabs, self)
        self.dashboard = Dashboard(tabs, self)
        self.flash_tab = FlashTab(tabs, self)
        self.build_backup_tab(tabs)
        self.build_dryrun_tab(tabs)
        self.wifi_tab = WifiTab(tabs, self)
        self.build_life_tab(tabs)
        self.build_settings(tabs)
        tabs.select('home')
        self.show_health_records()
        root.protocol('WM_DELETE_WINDOW', self.on_close)
        root.bind('<F5>', lambda _: self.detect())
        root.bind('<Control-l>', lambda _: self.show_logs())
        root.after(75, self.pump)
        root.after(250, self._passive_scan)

    def show_health_records(self):
        self.dashboard.update(fleet.summarize())

    def _health_job(self, wait=False):
        try:
            label = health.validate_label(self.health_label.get().strip())
            batch = self.health_batch.get().strip()
            if len(batch) > 64:
                raise ValueError('批次名称最多 64 个字符。')
        except ValueError as err:
            messagebox.showwarning('核对编号与批次', str(err))
            return
        job = self.base_job('health', wait=wait)
        if job:
            job.update(label=label, batch=batch, reset_after=False)
        return job

    def start_health(self):
        job = self._health_job()
        if job:
            self.launch(job, timeout=None)

    def wait_health(self):
        if self.wait_job:
            self._end_wait('已取消等待，未连接设备。')
            return
        job = self._health_job(wait=True)
        if not job:
            return
        devices, notes = detect.detect()
        if self._scan_failed(notes):
            messagebox.showwarning('端口枚举异常', '请先检查驱动，再开始等待。')
            return
        self.wait_token += 1
        self.wait_job = job
        self.wait_until = time.monotonic()+300
        self.wait_gone = bool(devices)
        self.dashboard.wait_btn.config(text='停止等待')
        self.dashboard.start_btn.config(state='disabled')
        self._wait_tick(self.wait_token)

    def _end_wait(self, message):
        self.wait_token += 1
        self.wait_job = None
        self.dashboard.wait_btn.config(text='等待插入')
        self.dashboard.start_btn.config(state='normal')
        self.dashboard.hint.config(text=message)
        self.banner.say('idle', message)

    def _wait_tick(self, token):
        if token != self.wait_token or not self.wait_job:
            return
        if time.monotonic() >= self.wait_until:
            self._end_wait('已等待 5 分钟，未连接设备。')
            return
        devices, notes = detect.detect()
        self._set_devices(devices, notes)
        if self._scan_failed(notes) or len(devices) > 1:
            self._end_wait('设备枚举异常或发现多台 9008，请只接一台再检测。')
            return
        if self.wait_gone:
            self.wait_gone = bool(devices)
        elif devices:
            job = self.wait_job
            job.update(mode=devices[0]['mode'], port=devices[0]['port'])
            self._end_wait(f'{job["label"]} 已接入，正在启动只读体检…')
            self.launch(job, timeout=None)
            return
        message = self.wait_job['label'] + (' · 请先拔掉当前设备' if self.wait_gone else ' · 按住按键插入，约 3 秒后松开')
        self.banner.say('busy', message)
        self.dashboard.hint.config(text=message)
        self.root.after(250, lambda: self._wait_tick(token))

    def build_backup_tab(self, tabs):
        frame = ttk.Frame(tabs)
        tabs.add(frame, key='backup')
        ttk.Label(frame, text='读取与保存分区', style='Title.TLabel').pack(anchor='w', padx=4, pady=(0, px(8)))
        bar = ttk.Frame(frame)
        bar.pack(fill='x', pady=4)
        self.probe_button = ttk.Button(bar, text='读取分区表', command=self.probe, style='Accent.TButton')
        self.probe_button.pack(side='left', padx=4)
        self.full_disk = tk.BooleanVar(value=False)
        actions = ttk.Frame(frame)
        actions.pack(fill='x', pady=px(7))
        ttk.Checkbutton(actions, text='同时全盘备份', variable=self.full_disk).pack(side='left', padx=4)
        self.reread = tk.BooleanVar(value=True)
        ttk.Checkbutton(actions, text='二次回读校验（推荐）', variable=self.reread).pack(side='left', padx=4)
        self.vote = tk.BooleanVar(value=False)
        ttk.Checkbutton(actions, text='不一致时多数表决', variable=self.vote).pack(side='left', padx=4)
        self.backup_button = ttk.Button(bar, text='备份所选分区', command=self.start_backup, state='disabled', style='Accent.TButton')
        self.backup_button.pack(side='left', padx=4)
        ttk.Button(bar, text='复核备份…', command=self.verify_existing).pack(side='left', padx=4)
        ttk.Button(bar, text='打开目录', command=lambda: self.open_folder(paths.backups_dir())).pack(side='right', padx=4)
        columns = ('index', 'name', 'first', 'size', 'note')
        body = ttk.Frame(frame)
        self.tree = ttk.Treeview(body, columns=columns, show='headings', selectmode='extended', height=9)
        for col, text, width in zip(columns, ('序号', '名称', '起始扇区', '大小', '说明'), (50, 130, 110, 120, 380)):
            self.tree.heading(col, text=text, anchor='w')
            self.tree.column(col, width=px(width), anchor='w')
        body.pack(fill='both', expand=True)
        scroll = ttk.Scrollbar(body, command=self.tree.yview)
        scroll.pack(side='right', fill='y')
        self.tree.config(yscrollcommand=scroll.set)
        self.tree.pack(side='left', fill='both', expand=True, padx=4, pady=4)
        ttk.Label(frame, text='按住 Ctrl 或 Shift 可多选。备份只读设备，结果保存在程序目录 .local\\backups\\。').pack(anchor='w', padx=4)

    def build_dryrun_tab(self, tabs):
        frame = ttk.Frame(tabs)
        tabs.add(frame, key='dry')
        ttk.Label(frame, text='离线核对写入计划', style='Title.TLabel').pack(anchor='w', padx=4, pady=(0, px(8)))
        ttk.Label(frame, text='演练只核对：目标分区是否允许、镜像大小/格式/摘要、是否已有同一设备的已校验备份。不会连接或写入设备。',
                  wraplength=px(680), style='Muted.TLabel').pack(anchor='w', padx=4, pady=4)
        row = ttk.Frame(frame)
        row.pack(fill='x', padx=4)
        self.backup_dir = tk.StringVar()
        ttk.Label(row, text='写前备份目录：').pack(side='left')
        ttk.Entry(row, textvariable=self.backup_dir).pack(side='left', fill='x', expand=True)
        ttk.Button(row, text='选择…', command=self.pick_backup_dir).pack(side='left', padx=4)
        self.write_rows = []
        for target in sorted(policy.ALLOWED_TARGETS):
            r = ttk.Frame(frame)
            r.pack(fill='x', padx=4, pady=2)
            enabled = tk.BooleanVar(value=False)
            image = tk.StringVar()
            digest = tk.StringVar()
            ttk.Checkbutton(r, text=f'{target:<9}', variable=enabled, width=11).pack(side='left')
            ttk.Entry(r, textvariable=image).pack(side='left', fill='x', expand=True)
            ttk.Button(r, text='镜像…', command=lambda v=image, e=enabled: self.pick_image(v, e)).pack(side='left', padx=2)
            ttk.Label(r, text='期望 SHA256（可选）').pack(side='left')
            ttk.Entry(r, textvariable=digest, width=18).pack(side='left', padx=2)
            self.write_rows.append((target, enabled, image, digest))
        ttk.Label(frame, text=f'禁写（硬编码，不可更改）：{", ".join(sorted(policy.DENIED_NAMES))}',
                  wraplength=px(680), style='Danger.TLabel').pack(anchor='w', padx=4, pady=4)
        ttk.Button(frame, text='运行演练', command=self.run_dryrun, style='Accent.TButton').pack(anchor='w', padx=4)
        self.dry_text = theme.text_widget(frame, height=10, wrap='word')
        self.dry_text.pack(fill='both', expand=True, padx=4, pady=4)

    def build_life_tab(self, tabs):
        frame = ttk.Frame(tabs)
        tabs.add(frame, key='life')
        ttk.Label(frame, text='查看 eMMC 状态', style='Title.TLabel').pack(anchor='w', padx=4, pady=(0, px(8)))
        ttk.Label(frame, wraplength=px(680), style='Muted.TLabel', justify='left', text=(
            '只读。棒子正常开机时，经 USB 网络和维护 SSH 读取系统里的寿命信息，这是最可靠的方式。'
            '9008 下能否读到取决于加载器，UFI003 常用的 8916 加载器不支持。')).pack(anchor='w', padx=6, pady=6)
        self.life_ssh = tk.StringVar(value='root@10.55.0.2')
        self.life_key = tk.StringVar()
        self.life_hosts = tk.StringVar()
        for row, (label, var, pick) in enumerate((('设备地址', self.life_ssh, False), ('维护 SSH 私钥', self.life_key, True),
                                                  ('known_hosts 文件', self.life_hosts, True))):
            line = ttk.Frame(frame)
            line.pack(fill='x', padx=6, pady=2)
            ttk.Label(line, text=label, width=16).pack(side='left')
            ttk.Entry(line, textvariable=var).pack(side='left', fill='x', expand=True)
            if pick:
                ttk.Button(line, text='选择…', command=lambda v=var: self.pick_file(v)).pack(side='left', padx=4)
        bar = ttk.Frame(frame)
        bar.pack(fill='x', padx=6, pady=6)
        self.life_button = ttk.Button(bar, text='读取（开机状态）', command=self.read_life_ssh, style='Accent.TButton')
        self.life_button.pack(side='left')
        ttk.Button(bar, text='读取（9008 状态）', command=self.read_life_9008).pack(side='left', padx=6)
        self.life_text = theme.text_widget(frame, height=10, wrap='word')
        self.life_text.pack(fill='both', expand=True, padx=6, pady=4)

    def pick_file(self, var):
        path = filedialog.askopenfilename(title='选择文件')
        if path:
            var.set(path)

    def show_life(self, text):
        self.life_text.delete('1.0', 'end')
        self.life_text.insert('end', text)

    def read_life_ssh(self):
        host, key, hosts = self.life_ssh.get().strip(), self.life_key.get(), self.life_hosts.get()
        self.life_button.config(state='disabled')
        self.show_life('正在读取…')

        def work():
            try:
                text = emmc_life.format_report(emmc_life.read_over_ssh(host, key, hosts))
            except emmc_life.LifeError as err:
                text = f'读取失败：{err}'
            self.root.after(0, lambda: (self.show_life(text), self.life_button.config(state='normal')))

        threading.Thread(target=work, daemon=True).start()

    def read_life_9008(self):
        job = self.base_job('storage')
        if job:
            self.show_life('正在连接 9008…')
            self.launch(job, timeout=PROBE_TIMEOUT)

    def build_settings(self, tabs):
        frame = ttk.Frame(tabs)
        tabs.add(frame, key='settings')
        ttk.Label(frame, text='9008 连接', style='Title.TLabel').pack(anchor='w', pady=(0, px(7)))
        ttk.Label(frame, text='按住设备按键插入 USB，保持约 3 秒再松开。VMware 弹窗请选择连接到主机。',
                  style='Muted.TLabel').pack(anchor='w')
        row = ttk.Frame(frame)
        row.pack(fill='x', pady=(px(15), px(10)))
        self.device_box = ttk.Combobox(row, textvariable=self.device_var, state='readonly')
        self.device_box.pack(side='left', fill='x', expand=True)
        theme.icon_button(row, '检测设备', 'refresh', self.detect).pack(side='left', padx=px(8))
        ttk.Button(row, text='识别型号', command=self.probe, style='Accent.TButton').pack(side='left')
        self.board_label = ttk.Label(frame, text='尚未识别型号', style='Muted.TLabel')
        self.board_label.pack(anchor='w')
        ttk.Checkbutton(frame, text='读取分区表、手动备份或查询寿命后，请求设备正常重启',
                        variable=self.reset_after).pack(anchor='w', pady=px(13))
        ttk.Separator(frame).pack(fill='x', pady=px(10))
        ttk.Label(frame, text='Firehose 加载器', style='Title.TLabel').pack(anchor='w', pady=(px(9), px(5)))
        self.loader_label = ttk.Label(frame, text='使用内置加载器，摘要已核对' if self.loader.get() else
                                      '请选择来源可信的 prog_emmc_firehose_8916.mbn 文件。', style='Muted.TLabel')
        self.loader_label.pack(anchor='w')
        loader = ttk.Frame(frame)
        loader.pack(fill='x', pady=px(12))
        ttk.Entry(loader, textvariable=self.loader, state='readonly').pack(side='left', fill='x', expand=True)
        ttk.Button(loader, text='选择文件…', command=self.pick_loader).pack(side='left', padx=(px(8), 0))
        if default_loader():
            ttk.Button(loader, text='恢复内置', command=self.use_builtin_loader).pack(side='left', padx=(px(8), 0))
        ttk.Separator(frame).pack(fill='x', pady=px(11))
        ttk.Label(frame, text='连接排查', style='Title.TLabel').pack(anchor='w', pady=(px(10), px(6)))
        for hint in ('检查设备管理器中是否有 05C6:9008。刷写需要 WinUSB，串口可用于只读检测。',
                     '连接后马上断开时，先检查虚拟机的 USB 接管、供电和插口，再尝试“等待插入”。',
                     '设备已正常开机时，使用左侧 USB 配网。此时无需进入 9008。',
                     '快捷键    F5 检测设备    Ctrl + L 操作日志    Ctrl + 1 至 8 切换页面'):
            ttk.Label(frame, text=hint, style='Muted.TLabel').pack(anchor='w', pady=px(4))

    def use_builtin_loader(self):
        path = default_loader()
        self.loader.set(path or '')
        self.loader_label.config(text='使用内置加载器，摘要已核对' if path else '内置加载器不可用')

    def append_log(self, text, tag=None):
        if tag is None and ('失败' in text or text.startswith('错误')):
            tag = 'error'
        stamp = time.strftime('%H:%M:%S  ')
        self._logs.append((stamp, text[:8192], tag))
        if len(self._logs) > 1200:
            del self._logs[:200]
        if self.log_window and self.log_window.winfo_exists():
            self._insert_logs(self._logs[-1:])

    def _insert_logs(self, rows):
        self.log.config(state='normal')
        for stamp, text, tag in rows:
            self.log.insert('end', stamp, 'time')
            self.log.insert('end', text+'\n', tag or ())
        if int(self.log.index('end-1c').split('.')[0]) > 3000:
            self.log.delete('1.0', '501.0')
        self.log.see('end')
        self.log.config(state='disabled')

    def show_logs(self):
        if self.log_window and self.log_window.winfo_exists():
            self.log_window.deiconify()
            self.log_window.lift()
            return
        window = self.log_window = tk.Toplevel(self.root)
        window.title('操作日志 · RustFlashKit')
        window.geometry(f'{px(820)}x{px(500)}')
        window.transient(self.root)
        body = ttk.Frame(window, padding=px(16))
        body.pack(fill='both', expand=True)
        bar = ttk.Frame(body)
        bar.pack(fill='x', pady=(0, px(10)))
        ttk.Label(bar, text='本次会话', style='Title.TLabel').pack(side='left')
        theme.icon_button(bar, '日志目录', 'folder', lambda: self.open_folder(paths.local_dir()/'logs')).pack(side='right')
        self.log = theme.text_widget(body, wrap='word')
        scroll = ttk.Scrollbar(body, command=self.log.yview)
        scroll.pack(side='right', fill='y')
        self.log.config(yscrollcommand=scroll.set)
        self.log.pack(fill='both', expand=True)
        self._insert_logs(self._logs)
        window.bind('<Escape>', lambda _: window.destroy())

    def pick_loader(self):
        if self.busy():
            messagebox.showinfo('请稍候', '已有操作正在进行，不能更换加载器。')
            return
        path = filedialog.askopenfilename(title='选择 Firehose 加载器', filetypes=[('加载器', '*.mbn *.elf *.bin'), ('所有文件', '*.*')])
        if not path:
            return
        try:
            digest = loader_digest(path)
        except OSError as err:
            messagebox.showerror('无法读取加载器', str(err))
            return
        self.loader.set(path)
        self.loader_label.config(text=policy.KNOWN_LOADERS.get(digest, f'未知加载器 SHA256 {digest[:16]}…（只读连接前须确认）'))

    @staticmethod
    def _scan_failed(notes):
        return any('枚举失败' in n for n in notes)

    def _passive_scan(self):
        if not self.proc and not self.wait_job and self.flash_tab.phase_index is None:
            self._scan(False)
        self.root.after(2500, self._passive_scan)

    def detect(self):
        if self.proc or self.wait_job or self.flash_tab.phase_index is not None:
            return
        self._scan(True)

    def _scan(self, manual):
        if self.scan_pending:
            return
        self.scan_pending = True
        def scan():
            try:
                devices, notes = detect.detect()
            except Exception as err:
                devices, notes = [], [f'枚举失败：{err}']
            self.events.put(dict(type='scan', devices=devices, notes=notes, manual=manual))
        threading.Thread(target=scan, daemon=True).start()

    def _set_devices(self, devices, notes, manual=False):
        failed = self._scan_failed(notes)
        ports = tuple((d['mode'], d['port']) for d in devices)
        if ports != self.last_ports or failed:
            self.invalidate_selection()
        if manual or ports != self.last_ports:
            self.append_log(f'找到 {len(devices)} 个 9008 设备')
            for note in notes:
                self.append_log('提示：'+note)
        self.last_ports = ports
        self.devices = devices
        names = [f'{d["mode"]}   {d["port"]}    {d["description"]}' for d in devices]
        self.device_box['values'] = names
        if len(names) == 1:
            self.device_box.current(0)
        else:
            self.device_var.set('未连接 9008 设备' if not names else '请只接入一个设备')
        self.banner.devices(devices, failed)
        self.dashboard.set_devices(devices, failed)
        if manual:
            self.banner.say('worried' if failed else 'idle', '端口枚举异常，请查看日志' if failed else
                            f'检测完成，发现 {len(devices)} 台 9008 设备')

    def invalidate_selection(self):
        self.device = self.layout = None
        self.board_label.config(text='尚未识别型号')
        self.backup_button.config(state='disabled')
        self.tree.delete(*self.tree.get_children())

    def chosen_device(self):
        devices, notes = detect.detect()
        self._set_devices(devices, notes)
        if len(devices) != 1 or self._scan_failed(notes):
            messagebox.showwarning('检查连接', '需要一个可识别的 9008 设备，请在连接设置中检查端口。')
            return None
        return devices[0]

    def busy(self):
        return self.proc is not None or self.wait_job is not None or self.flash_tab.phase_index is not None

    def base_job(self, action, wait=False):
        if self.busy():
            messagebox.showinfo('请稍候', '已有任务或等待中的操作，请先完成或停止等待。')
            return None
        loader = self.loader.get()
        if not loader or not os.path.isfile(loader):
            self.pages.select('settings')
            messagebox.showwarning('缺少加载器', '请先选择 Firehose 加载器文件。')
            return None
        device = {'mode': 'usb', 'port': ''} if wait else self.chosen_device()
        if device is None:
            return None
        try:
            digest = loader_digest(loader)
        except OSError as err:
            messagebox.showerror('加载器不可用', str(err))
            return None
        allow_unknown = digest not in policy.KNOWN_LOADERS
        if allow_unknown and not messagebox.askyesno('未知加载器', '这个加载器不在已知名单中，它会在设备内存里运行。\n确认来源可信并继续吗？'):
            return None
        return {'action': action, 'loader': loader, 'allow_unknown_loader': allow_unknown, 'loader_sha256': digest,
                'mode': device['mode'], 'port': device['port'], 'reset_after': self.reset_after.get()}

    def probe(self):
        job = self.base_job('probe')
        if job:
            self.launch(job, timeout=PROBE_TIMEOUT)

    def start_backup(self):
        names = [self.tree.set(i, 'name') for i in self.tree.selection()]
        if self.full_disk.get():
            names.append(backup.FULL_DISK)
        if not names:
            messagebox.showinfo('未选择', '在列表里选择要备份的分区，或勾选全盘备份')
            return
        job = self.base_job('backup')
        if not job:
            return
        if not self.layout:
            messagebox.showwarning('重新核对', '连接已变化，请先重新读取分区表。')
            return
        job.update(expected_gpt=self.layout['gpt_sha256'], partitions=names, reread=self.reread.get(), vote=self.vote.get(), backup_base=str(paths.backups_dir()))
        self.launch(job, timeout=None)

    def launch(self, job, timeout):
        self.append_log(f'开始：{job["action"]}')
        self.banner.say('busy')
        try:
            self.proc = worker.start(job)
        except (OSError, ValueError) as err:
            if job['action'] == 'preflight':
                self.flash_tab.unlock()
                self.flash_tab.state.set('预检无法启动，请查看操作日志。')
            self.handle({'type': 'error', 'message': str(err)})
            return
        self.running_job = job
        self.last_result = None
        self.error_reported = False
        self.read_started = None
        self.progress['value'] = 0
        if job['action'] not in ('flash', 'write'):
            self.cancel_button.pack(side='right', padx=px(8))
        self.progress.pack(side='right', padx=px(8))
        if job['action'] == 'health':
            self.dashboard.hint.config(text=job['label']+' 正在体检，请保持连接。')
        if job['action'] in ('flash', 'probe'):
            self.invalidate_selection()
        self.probe_button.config(state='disabled')
        self.backup_button.config(state='disabled')
        proc = self.proc
        threading.Thread(target=self.reader, args=(proc,), daemon=True).start()
        if timeout:
            self.root.after(timeout * 1000, lambda: self.timeout(proc))

    def reader(self, proc):
        for line in proc.stdout:
            self.events.put(worker.parse_line(line))
        proc.wait()
        self.events.put({'type': 'exit', 'code': proc.returncode, 'proc': proc})

    def timeout(self, proc):
        if self.proc is proc and proc.poll() is None:
            self.append_log('操作超时，已结束工作进程。设备可能仍停在 9008/Firehose，请检查后再操作，不要盲目重试。')
            proc.kill()

    def on_close(self):
        if self.proc is not None:
            if self.running_job['action'] in ('flash', 'write'):
                messagebox.showwarning('写入保护', '刷写阶段不能关闭窗口或取消，请保持连接。')
                return
            self.cancel()
            return
        if self.flash_tab.phase_index is not None:
            if not messagebox.askyesno('停止等待', '关闭后不会继续刷写。已写入的部分不会自动恢复，确认关闭？'):
                return
            self.flash_tab.stop_waiting()
        self.root.destroy()

    def cancel(self):
        if self.running_job and self.running_job['action'] in ('flash', 'write'):
            return
        if self.proc is not None and self.proc.poll() is None:
            if messagebox.askyesno('取消', '结束当前操作？已读的部分保留为 .partial 文件，不会被当成有效备份。'):
                self.proc.kill()

    def pump(self):
        try:
            while True:
                self.handle(self.events.get_nowait())
        except queue.Empty:
            pass
        finally:
            self.root.after(80, self.pump)

    def handle(self, event):
        kind = event.get('type')
        if kind == 'scan':
            self.scan_pending = False
            if not self.busy():
                self._set_devices(event['devices'], event['notes'], event['manual'])
            return
        if kind == 'result':
            self.last_result = event
        if kind == 'log':
            if event['message'].strip():
                self.append_log(event['message'])
        elif kind == 'progress':
            self.progress['value'] = event['done'] * 1000 // max(event['total'], 1)
            label, done, total = event['label'], event['done'], max(event['total'], 1)
            info = f'{label}   {done * 100 // total}%'
            if label.endswith('全盘两遍读取'):
                now = time.monotonic()
                if not self.read_started:
                    self.read_started = (now, done)
                start, first = self.read_started
                if now-start >= 1 and done > first:
                    speed = (done-first)/(now-start)
                    eta = round((total-done)/speed)
                    info += f'    {speed/2048:.1f} MiB/s    预计剩余 {eta//60:02}:{eta%60:02}'
                self.dashboard.hint.config(text=info)
            self.status.config(text=info)
        elif kind == 'device':
            self.device = event['device']
            chip = {True: 'MSM8916 ✓', False: '非 MSM8916', None: '未读到（设备可能已在 Firehose 模式）'}[self.device.get('chip_ok')]
            self.append_log(f'芯片：{chip}  HWID {self.device.get("hwid")}')
            if self.device.get('note'):
                self.append_log('提示：' + self.device['note'])
        elif kind == 'result' and event['action'] == 'health':
            self.show_health_records()
            self.append_log(health.format_report(event['report']) + f'\n报告：{event["folder"]}')
            status = event['report']['status']
            self.banner.say('happy' if status == 'read_stable' else 'worried',
                            event['report']['label'] + ' · ' + fleet.STATUS_TEXT[status])
            self.dashboard.hint.config(text=self.banner.message)
        elif kind == 'result' and event['action'] == 'preflight':
            self.flash_tab.show_preflight(event['result'])
        elif kind == 'result' and event['action'] == 'flash':
            self.flash_tab.on_result(event)
        elif kind == 'result' and event['action'] == 'storage':
            self.show_life(emmc_life.format_report(event['report']))
            self.banner.say('idle', '芯片寿命查询结束')
        elif kind == 'result' and event['action'] == 'probe':
            self.show_layout(event['layout'], event['warnings'])
            text = '棒子型号：' + board_id.describe(event['board'])
            self.board_label.config(text=text)
            self.append_log(text)
            self.banner.say('happy', '分区表已读取：主备 GPT 一致')
        elif kind == 'result':
            self.append_log(f'备份完成并校验通过：{event["folder"]}', 'ok')
            self.banner.say('happy')
            self.backup_dir.set(event['folder'])
            messagebox.showinfo('备份完成', f'备份已保存并校验：\n{event["folder"]}')
        elif kind == 'error':
            self.error_reported = True
            self.append_log('错误：' + event['message'])
            self.banner.say('worried')
            if self.flash_tab.phase_index is not None:
                self.flash_tab.on_error(event['message'])
                return
            messagebox.showerror('操作失败', event['message'] + '\n\n没有自动重试，也没有自动重启设备。')
        elif kind == 'exit' and event['proc'] is self.proc:
            self.show_health_records()
            if self.life_text.get('1.0', 'end').startswith('正在连接'):
                self.show_life('读取失败，详见下方日志。未写入设备。')
            action = self.running_job['action']
            self.running_job = self.proc = None
            self.cancel_button.pack_forget()
            self.progress.pack_forget()
            if not self.last_result or event['code']:
                if action == 'health':
                    self.dashboard.hint.config(text='体检未完成，请查看操作日志。')
                if action == 'flash':
                    self.flash_tab.pending_next = None
                if not self.error_reported:
                    self.banner.say('worried', '任务中断，请检查日志和设备状态。')
            if action == 'preflight':
                if not self.last_result or event['code']:
                    self.flash_tab.fingerprint = None
                    self.flash_tab.state.set('预检未完成或未通过。未写入设备，请检查操作日志。')
                self.flash_tab.unlock()
            self.probe_button.config(state='normal')
            self.backup_button.config(state='normal' if self.layout else 'disabled')
            if action == 'flash':
                self.flash_tab.on_exit()

    def show_layout(self, layout, warnings):
        self.layout = layout
        self.tree.delete(*self.tree.get_children())
        for p in layout['partitions']:
            if policy.is_denied(p['name']):
                note = '基带/NV/引导链：禁写（可备份）'
            elif p['name'] in policy.ALLOWED_TARGETS:
                note = '系统分区：可作为刷写目标'
            else:
                note = ''
            self.tree.insert('', 'end', values=(p['index'], p['name'], p['first_sector'], human(p['bytes']), note))
        self.append_log(f'分区表：主备 GPT 一致、CRC 正确，共 {len(layout["partitions"])} 个分区，磁盘 {human(layout["disk_bytes"])}')
        for w in warnings:
            self.append_log('提示：' + w)

    def verify_existing(self):
        folder = filedialog.askdirectory(title='选择备份目录', initialdir=str(paths.backups_dir()))
        if not folder:
            return
        manifest, errors = backup.verify_backup(folder)
        if manifest and not errors:
            messagebox.showinfo('复核通过', f'{len(manifest["items"])} 个镜像长度和 SHA256 与清单一致')
        else:
            messagebox.showerror('复核未通过', '\n'.join(errors))

    def pick_backup_dir(self):
        folder = filedialog.askdirectory(title='选择写前备份目录', initialdir=str(paths.backups_dir()))
        if folder:
            self.backup_dir.set(folder)

    def pick_image(self, var, enabled):
        path = filedialog.askopenfilename(title='选择镜像')
        if path:
            var.set(path)
            enabled.set(True)

    def run_dryrun(self):
        writes = [{'partition': t, 'image': i.get(), 'sha256': d.get()} for t, e, i, d in self.write_rows if e.get()]
        if not self.backup_dir.get():
            messagebox.showwarning('缺少备份', '先选择写前备份目录')
            return
        report = dryrun.run_dryrun(self.backup_dir.get(), writes)
        path = dryrun.save_report(report, paths.dryruns_dir())
        self.dry_text.delete('1.0', 'end')
        self.dry_text.insert('end', dryrun.format_report(report) + f'\n\n报告已保存：{path}\n本次演练未连接设备。')
        self.banner.say('happy' if report['passed'] else 'worried',
                        '演练通过（未写入设备）' if report['passed'] else '演练未通过，请查看报告')

    @staticmethod
    def open_folder(path):
        path.mkdir(parents=True, exist_ok=True)
        os.startfile(str(path))  # noqa: 仅 Windows


def human(n):
    for unit in ('B', 'KiB', 'MiB', 'GiB'):
        if n < 1024 or unit == 'GiB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024


def main():
    if os.name == 'nt':
        try:  # 声明支持高 DPI，避免 Windows 位图拉伸导致发糊
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0
