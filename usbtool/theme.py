# SPDX-License-Identifier: GPL-3.0-only
"""Scale-aware desktop styles. All actions use real keyboard-focusable buttons."""
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

from . import art

BG = '#F4F7FC'
CARD = '#FFFFFF'
BORDER = '#DFE6F1'
TEXT = '#172642'
MUTED = '#62728D'
ACCENT = art.BLUE
ACCENT_HOVER = '#204ADB'
ACCENT_SOFT = '#EDF3FF'
HEADER = '#111D35'
NAV = '#ACBBD6'
OK = '#087B5A'
WARN = '#B35A09'
DANGER = '#BE3D36'
FONT = 'Microsoft YaHei UI'
SCALE = 1.0


def px(value):
    return round(value*SCALE)


def font(size=14, bold=False, latin=False):
    return ('Segoe UI' if latin else FONT, -px(size), 'bold' if bold else 'normal')


def pick_font(root):
    families = set(tkfont.families(root))
    for name in ('Microsoft YaHei UI', 'Microsoft YaHei', 'PingFang SC', 'Noto Sans CJK SC', 'Segoe UI'):
        if name in families:
            return name
    return tkfont.nametofont('TkDefaultFont', root=root).actual('family')


def photo(parent, key, draw):
    root = parent._root()
    if not hasattr(root, '_art_cache'):
        root._art_cache = {}
    if key not in root._art_cache:
        root._art_cache[key] = ImageTk.PhotoImage(draw(), master=root)
    return root._art_cache[key]


def icon(parent, name, color=TEXT, size=18):
    size = px(size)
    return photo(parent, ('icon', name, color, size), lambda: art.icon(name, color, size))


def icon_button(parent, label, glyph, action, style='TButton', **kw):
    fg = {'Accent.TButton': CARD, 'Link.TButton': ACCENT, 'Nav.TButton': NAV,
          'Selected.Nav.TButton': CARD, 'Quiet.TButton': MUTED}.get(style, TEXT)
    return ttk.Button(parent, text='  '+label if label else '', image=icon(parent, glyph, fg, 17),
                      compound='left', command=action, style=style, **kw)


def _tile(root, color, outline, radius):
    """A stretchable nine-slice. Retain Tk references for the lifetime of this window."""
    radius = px(radius)
    def draw():
        # A tiny nine-slice centre makes Tk tile a full panel hundreds of
        # thousands of times, starving repaint events on high-DPI displays.
        s = radius*2 + (56 if radius == px(14) else 12)
        im = Image.new('RGBA', (s*4, s*4))
        ImageDraw.Draw(im).rounded_rectangle((1, 1, s*4-2, s*4-2), radius*4, fill=color,
                                             outline=outline, width=max(4, px(4)))
        return im.resize((s, s), Image.Resampling.LANCZOS)
    return photo(root, ('box', color, outline, radius), draw)


def _style_button(root, style, prefix, normal, hover, pressed, fg, border=None, disabled=None, bold=False):
    name = prefix + 'TButton'
    el = name+'.face'
    colors = [normal, disabled or '#F0F3F8', pressed, hover, normal]
    tiles = [_tile(root, c, (ACCENT if i == 4 and border else border) or c, 8) for i, c in enumerate(colors)]
    if el not in style.element_names():
        style.element_create(el, 'image', tiles[0], ('disabled', tiles[1]), ('pressed', tiles[2]),
                             ('active', tiles[3]), ('focus', tiles[4]), border=px(8)+1, sticky='nsew')
    style.layout(name, [(el, {'sticky': 'nsew', 'children': [
        ('Button.padding', {'sticky': 'nsew', 'children': [('Button.label', {'sticky': 'nsew'})]})]})])
    nav = 'Nav.' in prefix
    style.configure(name, anchor='w' if nav else 'center', background=HEADER if nav else BG if prefix == 'Quiet.' else CARD,
                    padding=(px(8 if nav else 6), px(4 if nav else 1)), font=font(15 if nav else 14, bold), foreground=fg,
                    width=0, relief='flat', borderwidth=0)
    style.map(name, background=[('disabled', CARD)], foreground=[('disabled', '#F9FBFF' if disabled else '#98A7BB'),
                                ('active', CARD if nav else fg)])


def apply(root):
    global FONT, SCALE
    FONT = pick_font(root)
    # Large Windows text should not push essential controls below the working area.
    SCALE = max(.86, min(root.winfo_fpixels('1i') / 96, root.winfo_screenwidth()/1050, root.winfo_screenheight()/775))
    root.configure(background=BG)
    root.option_add('*TEntry.Font', font())
    root.option_add('*TCombobox.Font', font())
    root.option_add('*Listbox.Font', font())
    root.option_add('*TButton.cursor', 'hand2')
    root.option_add('*tearOff', False)
    style = ttk.Style(root)
    style.theme_use('clam')
    style.configure('.', background=CARD, foreground=TEXT, font=font(), bordercolor=BORDER,
                    lightcolor=CARD, darkcolor=CARD, troughcolor=BORDER, focuscolor=ACCENT)
    style.configure('TFrame', background=CARD)
    for name, color in (('Page', BG), ('Side', HEADER), ('Card', CARD), ('Soft', '#F7F9FD')):
        style.configure(name+'.TFrame', background=color)
        style.configure(name+'.TLabel', background=color)
    if 'Panel.surface' not in style.element_names():
        for key, color, edge, radius in [('Panel', CARD, BORDER, 14), ('Hint', ACCENT_SOFT, ACCENT_SOFT, 10),
                                         ('Badge', CARD, CARD, 9)]:
            el = key+'.surface'
            style.element_create(el, 'image', _tile(root, color, edge, radius), border=px(radius)+1, sticky='nsew')
            style.layout(key+'.TFrame', [(el, {'sticky': 'nsew'})])
            style.configure(key+'.TFrame', background=BG)
    style.configure('TLabel', background=CARD, foreground=TEXT)
    style.configure('Muted.TLabel', foreground=MUTED, font=font(13))
    style.configure('Danger.TLabel', foreground=DANGER, font=font(13))
    style.configure('Title.TLabel', foreground=TEXT, font=font(17, True))
    style.configure('PageTitle.TLabel', background=BG, foreground=TEXT, font=font(23, True))
    style.configure('Caption.TLabel', background=BG, foreground=MUTED, font=font(13))
    style.configure('TLabelframe', background=CARD, bordercolor=BORDER, relief='solid', borderwidth=1)
    style.configure('TLabelframe.Label', background=CARD, foreground=TEXT, font=font(14, True))

    _style_button(root, style, '', CARD, '#F3F7FF', '#E5EEFF', TEXT, BORDER)
    _style_button(root, style, 'Accent.', ACCENT, ACCENT_HOVER, '#1743C5', CARD, disabled='#A9BFF7', bold=True)
    _style_button(root, style, 'Link.', CARD, ACCENT_SOFT, '#E3EAFF', ACCENT)
    _style_button(root, style, 'Quiet.', BG, '#E8EEFA', '#E1E9F8', MUTED)
    _style_button(root, style, 'Nav.', HEADER, '#1F3050', '#273A5D', NAV)
    _style_button(root, style, 'Selected.Nav.', ACCENT, '#3966FF', '#204ADB', CARD, bold=True)
    style.configure('TCheckbutton', background=CARD, foreground=TEXT, indicatorbackground=CARD,
                    indicatorforeground=ACCENT, indicatormargin=(0, 0, px(6), 0))
    style.map('TCheckbutton', background=[('active', CARD)], indicatorbackground=[('selected', ACCENT_SOFT)])
    style.configure('TEntry', fieldbackground=CARD, bordercolor=BORDER, lightcolor=CARD, darkcolor=CARD,
                    insertcolor=ACCENT, padding=px(7))
    style.map('TEntry', bordercolor=[('focus', ACCENT)], lightcolor=[('focus', ACCENT)])
    style.configure('TCombobox', fieldbackground=CARD, background=CARD, bordercolor=BORDER, arrowcolor=MUTED,
                    padding=px(6))
    style.map('TCombobox', fieldbackground=[('readonly', CARD)], foreground=[('readonly', TEXT)],
              selectbackground=[('readonly', CARD)], selectforeground=[('readonly', TEXT)], bordercolor=[('focus', ACCENT)])
    root.option_add('*TCombobox*Listbox.background', CARD)
    root.option_add('*TCombobox*Listbox.selectBackground', ACCENT)
    style.configure('Treeview', background=CARD, fieldbackground=CARD, foreground=TEXT, rowheight=px(36),
                    bordercolor=BORDER, borderwidth=0, relief='flat', font=font(13))
    style.configure('Treeview.Heading', background='#F5F8FC', foreground=MUTED, font=font(13, True), padding=px(7),
                    relief='flat', bordercolor='#F5F8FC', lightcolor='#F5F8FC', darkcolor='#F5F8FC')
    style.map('Treeview', background=[('selected', '#E9F1FF')], foreground=[('selected', ACCENT)])
    style.configure('Accent.Horizontal.TProgressbar', troughcolor='#DFE7F6', background=ACCENT,
                    bordercolor='#DFE7F6', lightcolor=ACCENT, darkcolor=ACCENT, thickness=px(5))
    style.configure('Vertical.TScrollbar', background=BORDER, troughcolor=CARD, arrowcolor=MUTED,
                    bordercolor=CARD, lightcolor=CARD, darkcolor=CARD, arrowsize=px(11))
    return FONT


def text_widget(parent, **options):
    widget = tk.Text(parent, background='#F8FAFE', foreground=TEXT, insertbackground=ACCENT, relief='flat',
                     highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
                     selectbackground='#DDE8FF', selectforeground=TEXT, padx=px(14), pady=px(10), font=font(13),
                     spacing2=px(3), spacing3=px(4), **options)
    widget.tag_configure('error', foreground=DANGER)
    widget.tag_configure('ok', foreground=OK)
    widget.tag_configure('time', foreground=MUTED)
    widget.tag_configure('title', foreground=TEXT, font=font(16, True), spacing1=px(8))
    return widget


def listbox(parent, **options):
    return tk.Listbox(parent, background=CARD, foreground=TEXT, relief='flat', highlightthickness=1,
                      highlightbackground=BORDER, highlightcolor=ACCENT, selectbackground=ACCENT_SOFT,
                      selectforeground=TEXT, activestyle='none', **options)
