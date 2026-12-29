# SPDX-License-Identifier: GPL-3.0-only
"""“一键刷机”页：导入刷机包 -> 确认一次 -> 自动预检、备份、写入；中途提示拔插一次。"""
import threading
import time
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import detect, edl_link, flashpack, oneclick, theme
from .theme import px
from .gui_firmware import FirmwareDialog

POLL_MS = 800
CONFIRM_WORD = '确认刷机'
HOW_TO_ENTER = '请拔掉棒子，等 5 秒，按住按键插回电脑，继续按住 3 秒再松开（指示灯不亮）。'


class FlashTab:
    def __init__(self, tabs, app):
        self.app = app
        self.pack_dir = None
        self.manifest = None
        self.phase_index = None
        self.retry = False
        self.seen_gone = False
        self.running = False
        self.pending_next = None
        frame = ttk.Frame(tabs)
        tabs.add(frame, text='一键刷机')
        self.manifest_sha = self.loader_sha = self.bound_loader = None
        self.fingerprint = self.preparation = None
        self.importing = False
        self.timer = None
        self.port = ''
        self.stages = []
        strip = ttk.Frame(frame)
        strip.pack(fill='x', pady=(0, px(18)))
        for i, title in enumerate(('选择固件', '检查与备份', '写入与读回', '开机待核对')):
            strip.columnconfigure(i, weight=1, uniform='stage')
            label = ttk.Label(strip, text=f'0{i+1}    {title}', anchor='center', padding=px(10),
                              font=theme.font(14, True))
            label.grid(row=0, column=i, sticky='ew', padx=px(2))
            self.stages.append(label)
        self.stage(0)
        bar = ttk.Frame(frame)
        bar.pack(fill='x', pady=px(5))
        self.import_button = theme.icon_button(bar, '导入固件包', 'package', self.import_pack)
        self.import_button.pack(side='right')
        self.kit_button = ttk.Button(bar, text='双机型固件', command=self.open_firmware)
        self.kit_button.pack(side='right', padx=px(8))
        self.pack_label = ttk.Label(bar, text='尚未导入固件包', style='Title.TLabel', wraplength=px(390))
        self.pack_label.pack(side='left', fill='x', expand=True)
        self.pack_info = ttk.Label(frame, text='请选择已签名的 .rshpack 文件。', style='Muted.TLabel', wraplength=px(685))
        self.pack_info.pack(anchor='w', pady=(0, px(16)))
        ttk.Separator(frame).pack(fill='x')
        ttk.Label(frame, text='刷写将替换原系统和数据。工具保留本机基带、NV 与校准信息。', style='Danger.TLabel',
                  wraplength=px(680)).pack(anchor='w', pady=(px(14), px(7)))
        bar2 = ttk.Frame(frame)
        bar2.pack(fill='x', pady=px(6))
        self.check_button = theme.icon_button(bar2, '只读预检', 'dry', self.preflight, state='disabled')
        self.check_button.pack(side='left', padx=(0, px(10)))
        self.start_button = theme.icon_button(bar2, '开始刷写', 'flash', self.start, 'Accent.TButton', state='disabled')
        self.start_button.pack(side='left')
        self.stop_button = ttk.Button(bar2, text='停止等待', command=self.stop_waiting, state='disabled')
        self.stop_button.pack(side='right')
        self.state = tk.StringVar(value='预检可先检查机型、启动组件和空间。预检后请重新进入 9008 再刷写。')
        ttk.Label(frame, textvariable=self.state, wraplength=px(690), justify='left',
                  foreground=theme.ACCENT).pack(anchor='w', pady=px(12))
        self.steps = theme.text_widget(frame, height=8, wrap='word')
        self.steps.config(state='disabled')
        self.steps.pack(fill='both', expand=True, pady=px(4))
        self.restore_last()

    def stage(self, index):
        for i, label in enumerate(self.stages):
            label.config(background=theme.ACCENT_SOFT if i == index else '#F4F7FC',
                         foreground=theme.ACCENT if i == index else theme.OK if i < index else theme.MUTED)

    def lock(self):
        for button in (self.check_button, self.start_button, self.import_button, self.kit_button):
            button.config(state='disabled')

    def unlock(self):
        self.import_button.config(state='normal')
        self.kit_button.config(state='normal')
        for button in (self.check_button, self.start_button):
            button.config(state='normal' if self.manifest else 'disabled')

    def bind_package(self):
        manifest = flashpack.check_imported(self.pack_dir, expected_digest=self.manifest_sha)
        if not manifest or manifest != self.manifest:
            messagebox.showerror('固件已变化', '请重新导入并核对固件。')
            return False
        loader = manifest.get('loader')
        path = self.pack_dir / loader['file'] if loader else self.app.loader.get()
        try:
            self.bound_loader = str(Path(path).resolve())
            self.loader_sha, _ = edl_link.check_loader(self.bound_loader, bool(loader))
            if loader and self.loader_sha != loader['sha256']:
                raise ValueError('包内加载器校验失败')
        except (ValueError, OSError, edl_link.LinkError) as err:
            messagebox.showerror('请检查加载器', str(err))
            return False
        return True

    def preflight(self):
        if self.app.busy() or self.importing or not self.bind_package():
            return
        device = self.app.chosen_device()
        if not device:
            return
        if device['mode'] != 'usb':
            messagebox.showwarning('驱动不符', '刷写预检需要 WinUSB。')
            return
        self.fingerprint = None
        self.lock()
        self.stage(1)
        self.state.set('只读预检中，不写入、不重启。')
        job = dict(action='preflight', mode='usb', port=device['port'], pack_dir=str(self.pack_dir),
                   expected_manifest_sha256=self.manifest_sha, loader=self.bound_loader,
                   loader_sha256=self.loader_sha, allow_unknown_loader=bool(self.manifest.get('loader')))
        self.app.launch(job, timeout=None)

    def show_preflight(self, result):
        self.fingerprint = result['device_fingerprint']
        self.state.set('预检通过。刷写时请拔插同一台设备重新进入 9008。')
        self.app.banner.say('happy', '只读预检通过，未写入设备')
        space = result['space']
        self.note(f'预检通过  ·  {result["board"]["family"]}  ·  TZ / HYP 均为 64 位')
        self.note(f'本机可用 {space["free_bytes"]/2**30:.2f} GiB，预计需要 {space["required_bytes"]/2**30:.2f} GiB。')
        self.note('本次没有改动分区。启动与无线功能需实机另行核对。')

    def note(self, text):
        self.steps.config(state='normal')
        self.steps.insert('end', text + '\n')
        self.steps.config(state='disabled')
        self.steps.see('end')

    def restore_last(self):
        folders = [p for p in flashpack.packs_dir().iterdir() if p.is_dir() and len(p.name) == 16 and all(c in '0123456789abcdef' for c in p.name)]
        for folder in sorted(folders, key=lambda p: p.stat().st_mtime, reverse=True):
            manifest = flashpack.check_imported(folder)
            if manifest:
                self.use_pack(folder, manifest)
                return

    def use_pack(self, folder, manifest):
        if not manifest:
            self.import_failed('校验失败，请重新选择固件包。')
            return
        if self.phase_index is not None:
            return
        try:
            digest = flashpack.manifest_digest(folder)
            if flashpack.check_imported(folder, expected_digest=digest) != manifest:
                raise flashpack.PackError('导入后固件已变化')
        except flashpack.PackError as err:
            self.import_failed(str(err))
            return
        self.manifest_sha = digest
        self.fingerprint = self.preparation = None
        self.pack_dir, self.manifest = folder, manifest
        boards = ' / '.join(flashpack.supported_families(manifest))
        mb = sum(i['bytes'] for i in manifest['images'].values()) / 2**20
        self.pack_label.config(text=manifest['name'])
        self.pack_info.config(text=f'{manifest["version"]}  ·  {boards}  ·  {mb:.1f} MiB  ·  清单已验签')
        self.stage(0)
        self.state.set('预检可先检查机型、启动组件和空间。预检后请重新进入 9008 再刷写。')
        self.steps.config(state='normal')
        self.steps.delete('1.0', 'end')
        self.steps.config(state='disabled')
        self.note(f'清单 SHA256   {digest}')
        for name in flashpack.IMAGES:
            self.note(f'{name}\t\t{manifest["images"][name]["bytes"]/2**20:.2f} MiB')
        self.importing = False
        self.unlock()

    def open_firmware(self, path=None):
        if not self.importing and not self.app.busy():
            # Never leave a previous single-slot pack armed when selecting an upgrade.
            self.manifest = self.manifest_sha = self.pack_dir = None
            self.fingerprint = self.preparation = self.bound_loader = self.loader_sha = None
            self.pack_label.config(text='尚未导入整机包')
            self.pack_info.config(text='升级文件请在设备网页使用，勿点击开始刷写。')
            self.state.set('固件中心不会执行 9008 写入。刷写单槽系统前请重新导入匹配的整机包。')
            self.stage(0)
            self.steps.config(state='normal')
            self.steps.delete('1.0', 'end')
            self.steps.config(state='disabled')
            self.unlock()
            FirmwareDialog(self.app, path)

    def import_pack(self):
        if self.importing or self.phase_index is not None or self.app.busy():
            return
        path = filedialog.askopenfilename(title='选择刷机包', filetypes=[('RustSimHub 固件', ('*.rshpack', '*.rshbundle')), ('所有文件', '*.*')])
        if not path:
            return
        if path.lower().endswith(('.rshbundle', '131-preview.rshpack')):
            self.open_firmware(path)
            return
        self.importing = True
        self.lock()
        self.pack_info.config(text='')
        self.manifest = None
        self.pack_label.config(text='正在校验并导入…')

        def progress(done, total):
            self.app.root.after(0, lambda: self.pack_label.config(text=f'正在校验并导入… {done * 100 // max(total, 1)}%'))

        def work():
            try:
                folder = flashpack.import_pack(path, progress)
                manifest = flashpack.check_imported(folder)
                self.app.root.after(0, lambda: self.use_pack(folder, manifest))
            except (flashpack.PackError, OSError) as err:
                message = str(err)
                self.app.root.after(0, lambda: self.import_failed(message))


        threading.Thread(target=work, daemon=True).start()

    def import_failed(self, message):
        self.importing = False
        self.unlock()
        self.pack_label.config(text='导入失败')
        messagebox.showerror('导入失败', message)

    def start(self):
        if self.app.busy() or self.importing or not self.bind_package():
            return
        if not self.manifest.get('loader') and not self.app.loader.get():
            messagebox.showwarning('缺少加载器', '这个刷机包没有带加载器，请先在上方选择 Firehose 加载器')
            return
        answer = simpledialog.askstring('确认刷机', (
            f'将把棒子刷成“{self.manifest["name"]} {self.manifest["version"]}”。\n\n'
            '会改写：分区表、aboot、boot、NSHSTATE、rootfs，棒子原来的安卓系统和数据都会被清掉。\n'
            '不会写：基带、NV、校准分区（写入前后都会核对）。\n\n'
            f'确认的话请输入：{CONFIRM_WORD}'), parent=self.app.root)
        if answer != CONFIRM_WORD:
            return
        self.steps.config(state='normal')
        self.steps.delete('1.0', 'end')
        self.steps.config(state='disabled')
        self.retry = False
        self.begin_phase(0, first=not self.fingerprint)

    def begin_phase(self, index, first=False):
        self.lock()
        self.stage(index+1)
        self.deadline = time.monotonic()+300
        self.phase_index = index
        self.seen_gone = first
        self.stop_button.config(state='normal')
        self.start_button.config(state='disabled')
        self.app.banner.say('busy', '等待棒子进入 9008')
        self.state.set(('准备阶段  ·  ' if index == 0 else '系统阶段  ·  ') + HOW_TO_ENTER)
        self.poll()

    def stop_waiting(self):
        if self.running:
            return
        self.phase_index = None
        self.unlock()
        self.app.banner.say('idle', '等待已停止，已写入的部分不会自动恢复。')
        self.state.set('已停止等待，已写入的部分不会自动恢复。再次刷写时会重新核对。')
        self.stop_button.config(state='disabled')
        self.start_button.config(state='normal')

    def poll(self):
        if self.timer is not None:
            self.app.root.after_cancel(self.timer)
            self.timer = None
        if self.phase_index is None or self.running:
            return
        if time.monotonic() > self.deadline:
            self.stop_waiting()
            self.state.set('等待 5 分钟超时，已停止。请核对设备和已完成的阶段。')
            return
        if self.app.proc is not None:  # 别的操作还在跑：等它结束，不打开设备
            self.timer = self.app.root.after(POLL_MS, self.poll)
            return
        devices, _notes = detect.detect()
        if any('枚举失败' in n for n in _notes):
            self.on_error('端口枚举异常，请重新检测。')
            return
        if not self.seen_gone:
            # 上一阶段结束后要先看到棒子被拔掉：再次连接必须是全新进入的 9008
            self.seen_gone = not devices
        elif devices:
            usb = [d for d in devices if d['mode'] == 'usb']
            if len(devices) > 1:
                self.state.set('检测到多个 9008 设备，请只插一根棒子')
            elif usb:
                self.port = usb[0]['port']
                self.launch_phase()
                return
            else:
                self.state.set('棒子已进入 9008，但驱动不是 WinUSB。请在设备管理器把它换成 QHSUSB__BULK（WinUSB），换好后会自动继续。')
        self.timer = self.app.root.after(POLL_MS, self.poll)

    def launch_phase(self):
        phase, chunk = oneclick.PHASES[self.phase_index]
        self.stop_button.config(state='disabled')
        names = {'prepare': '正在备份、检查芯片并写分区表，请不要拔线…', 'images': '正在写入系统，大约需要 10–20 分钟，请不要拔线…'}
        self.state.set(names[phase])
        loader = self.manifest.get('loader')
        job = {'action': 'flash', 'mode': 'usb', 'port': self.port, 'pack_dir': str(self.pack_dir), 'phase': phase, 'chunk': chunk,
               'confirmed': True, 'retry': self.retry, 'reset_after': False,
               'expected_manifest_sha256': self.manifest_sha, 'expected_fingerprint': self.fingerprint,
               'expected_preparation_sha256': self.preparation, 'loader_sha256': self.loader_sha,
               'loader': self.bound_loader,
               'allow_unknown_loader': bool(loader)}
        self.running = True
        self.pending_next = None
        self.app.launch(job, timeout=None)

    def on_result(self, event):
        result = event['result']
        if self.manifest_sha and (result.get('manifest_sha256') != self.manifest_sha
                                  or result.get('phase') != oneclick.PHASES[self.phase_index][0]
                                  or result.get('done') is not (self.phase_index == 1)
                                  or not flashpack.HEX64.fullmatch(str(result.get('device_fingerprint')))
                                  or (self.fingerprint and self.fingerprint != result.get('device_fingerprint'))
                                  or (not result.get('done') and not flashpack.HEX64.fullmatch(str(result.get('preparation_sha256'))))):
            self.on_error('工作进程返回的信息与本次刷写不匹配，请检查报告。')
            return
        for name in result['written']:
            self.note(f'{name}：已写入并校验通过')
        for name in result['skipped']:
            self.note(f'{name}：目标布局匹配，跳过' if name == 'gpt' else f'{name}：三遍核对一致，跳过')
        if result['done']:
            self.stage(3)
            self.running = False
            self.fingerprint = None
            self.unlock()
            self.phase_index = None
            self.state.set('写入核对完成，已请求重启。请等待 USB 网卡出现后核对开机状态。')
            self.app.banner.say('idle', '已核对写入，开机待确认')
            self.start_button.config(state='normal')
            messagebox.showinfo('开机待确认', '写入已核对并请求重启。请在 USB 配网页确认设备能正常连接。')
        else:
            self.fingerprint = result.get('device_fingerprint')
            self.preparation = result.get('preparation_sha256')
            if result.get('retry_used'):
                self.retry = False
            self.pending_next = self.phase_index + 1

    def on_error(self, message):
        self.pending_next = None
        self.running = False
        was_running = self.phase_index is not None
        self.phase_index = None
        self.unlock()
        if not was_running:
            return
        self.state.set('已停止，详情见下方。重新开始前请核对报告，已写入的部分不会自动恢复。')
        self.note('已停止：' + message)
        self.stop_button.config(state='disabled')
        self.start_button.config(state='normal')
        if '再次确认' in message and messagebox.askyesno('重试？', message + '\n\n要重试这一步吗？（需要重新进入 9008）'):
            self.retry = True
            self.begin_phase(0)

    def on_exit(self):
        next_phase, self.pending_next = self.pending_next, None
        if self.phase_index is None or not self.running:
            return
        self.running = False
        if next_phase is not None:
            self.begin_phase(next_phase)
        else:  # 被取消或进程异常退出，没有结果也没有错误事件
            self.on_error('工作进程提前结束（可能被取消）。写入结果不明，重新开始时会核对已写内容。')
