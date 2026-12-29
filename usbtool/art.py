# SPDX-License-Identifier: GPL-3.0-only
"""Original vector-style artwork for the desktop. No external fonts or assets."""
from functools import lru_cache
from math import cos, radians, sin

from PIL import Image, ImageDraw, ImageFilter, ImageOps

INK = '#243552'
BLUE = '#305CF5'


def brand(size=64):
    im = Image.new('RGBA', (192, 192))
    p = ImageDraw.Draw(im)
    p.rounded_rectangle((0, 0, 191, 191), radius=53, fill=BLUE)
    p.polygon([(108, 22), (42, 106), (85, 106), (68, 170), (151, 78), (105, 78), (124, 22)], fill='white')
    p.polygon([(68, 170), (85, 106), (123, 106)], fill='#88E5FF')
    return im.resize((size, size), Image.Resampling.LANCZOS)


def icon(name, color=INK, size=22):
    """Draw on a 24-unit grid, keeping all strokes crisp at fractional DPI."""
    k = 8
    im = Image.new('RGBA', (24*k, 24*k))
    p = ImageDraw.Draw(im)

    def scaled(coords):
        return tuple(round(v*k) for v in coords)

    def line(*coords, w=1.8):
        p.line(scaled(coords), fill=color, width=round(w*k), joint='curve')
        for x, y in (coords[:2], coords[-2:]):
            p.ellipse(scaled((x-w/2, y-w/2, x+w/2, y+w/2)), fill=color)

    def rect(x, y, x2, y2, r=1.6, w=1.8):
        p.rounded_rectangle(scaled((x, y, x2, y2)), radius=round(r*k), outline=color, width=round(w*k))

    def circle(x, y, r, fill=False):
        p.ellipse(scaled((x-r, y-r, x+r, y+r)), outline=color, width=14, fill=color if fill else None)

    if name == 'home':
        for x, y in ((2, 2), (13.5, 2), (2, 13.5), (13.5, 13.5)):
            rect(x, y, x+8.5, y+8.5, 2.2)
    elif name == 'health':
        line(2, 12, 7, 12, 10, 3, 14, 21, 17, 12, 22, 12, w=2)
    elif name == 'flash':
        line(14, 2, 4, 14, 11, 14, 10, 22, 20, 10, 13, 10, 14, 2)
    elif name == 'backup':
        rect(2, 13, 22, 21.5, 2.5)
        line(12, 2, 12, 10)
        line(8, 6.5, 12, 10.5, 16, 6.5)
        circle(17.8, 17.2, .9, True)
    elif name == 'dry':
        line(12, 2, 20, 5, 20, 11, 19, 15, 16, 19, 12, 22, 8, 19, 5, 15, 4, 11, 4, 5, 12, 2)
        line(8.5, 11.5, 11, 14, 15.8, 9)
    elif name == 'life':
        rect(4, 4, 20, 20, 3)
        rect(8.3, 8.3, 15.7, 15.7, 1)
        for n in (8, 12, 16):
            line(n, 2, n, 4)
            line(n, 20, n, 22)
            line(2, n, 4, n)
            line(20, n, 22, n)
    elif name == 'wifi':
        for r in (6, 10.5, 15):
            p.arc(scaled((12-r, 19-r, 12+r, 19+r)), 225, 315, color, width=15)
        circle(12, 19, 1.4, True)
    elif name == 'settings':
        for x, y in ((8, 5), (16, 12), (9, 19)):
            line(3, y, x-2.5, y)
            line(x+2.5, y, 21, y)
            circle(x, y, 2.8)
    elif name == 'refresh':
        p.arc(scaled((2, 2, 22, 22)), -120, 168, color, width=16)
        line(6.8, 2.2, 6.8, 7.5, 12.1, 7.5)

    elif name == 'scan':
        for x, y, a, b in ((3, 3, 1, 1), (21, 3, -1, 1), (3, 21, 1, -1), (21, 21, -1, -1)):
            line(x + 5*a, y, x, y, x, y + 5*b)
        line(3, 12, 21, 12)
    elif name == 'export':
        line(12, 2, 12, 15)
        line(7.5, 10.5, 12, 15, 16.5, 10.5)
        line(3, 15, 3, 20, 21, 20, 21, 15)
    elif name == 'folder':
        line(2.5, 19.5, 2.5, 4, 9.5, 4, 12, 7, 21.5, 7, 21.5, 19.5, 2.5, 19.5)
        line(3, 10, 21, 10)
    elif name == 'usb':
        rect(5.5, 8, 18.5, 22, 3)
        rect(7.5, 1.8, 16.5, 9.2, .7)
        line(10.6, 5, 10.6, 5.8, w=1.3)
        line(13.4, 5, 13.4, 5.8, w=1.3)
        line(10.5, 18, 13.5, 18)
    elif name in ('check', 'alert', 'clock', 'help', 'stop'):
        circle(12, 12, 9.8)
        if name == 'check':
            line(7.5, 12.2, 10.7, 15.4, 16.8, 9.2, w=2)
        elif name == 'alert':
            line(12, 7.3, 12, 12.8, w=2.2)
            circle(12, 16.6, 1.1, True)
        elif name == 'clock':
            line(12, 6.3, 12, 12.2, 15.7, 14.7)
        elif name == 'stop':
            rect(9, 9, 15, 15, .5)
        else:
            p.arc(scaled((8.7, 6.2, 15.3, 13)), 188, 450, color, width=14)
            line(12, 12.4, 12, 13.5)
            circle(12, 16.7, .95, True)
    elif name == 'log':
        rect(1.5, 3.5, 22.5, 20.5, 3)
        line(6, 9, 9, 12, 6, 15)
        line(12, 15, 17, 15)
    elif name == 'right':
        line(9, 6, 15, 12, 9, 18)
    elif name == 'arrow':
        line(3, 12, 21, 12)
        line(14, 5, 21, 12, 14, 19)
    elif name == 'list':
        for y in (5, 12, 19):
            circle(3.5, y, 1, True)
            line(8, y, 21, y)
    elif name == 'package':
        line(12, 2, 21, 7, 21, 17, 12, 22, 3, 17, 3, 7, 12, 2)
        line(3, 7, 12, 12, 21, 7)
        line(12, 12, 12, 21)
        line(8, 5, 16.5, 9.5, w=1.4)
    else:
        raise ValueError(name)
    return im.resize((size, size), Image.Resampling.LANCZOS)


def _gradient(size, start, end, side=False):
    ramp = Image.linear_gradient('L')
    if side:
        ramp = ramp.transpose(Image.Transpose.ROTATE_90)
    return ImageOps.colorize(ramp.resize(size), start, end).convert('RGBA')


def _shell(size, radius, start, end, edge):
    im = _gradient(size, start, end)
    alpha = Image.new('L', size)
    box = (0, 0, size[0]-1, size[1]-1)
    ImageDraw.Draw(alpha).rounded_rectangle(box, radius, 255)
    im.putalpha(alpha)
    ImageDraw.Draw(im).rounded_rectangle(box, radius, outline=edge, width=2)
    return im


@lru_cache(maxsize=1)
def _stick():
    """A small extruded USB modem, drawn at 3x and projected onto the banner."""
    face = Image.new('RGBA', (810, 258))
    # Bevelled metal USB-A connector
    face.alpha_composite(_shell((200, 148), 9, '#B3C7E9', '#F9FCFF', '#8FA3C6'), (3, 60))
    face.alpha_composite(_shell((193, 135), 7, '#FFFFFF', '#B0C2DF', '#CAD8ED'), (5, 57))
    p = ImageDraw.Draw(face)
    p.rectangle((7, 73, 155, 77), fill='#EDF4FF')
    for y in (86, 146):
        p.rounded_rectangle((59, y, 99, y+22), 4, '#788AAA', outline='#EBF4FF', width=3)
        p.rounded_rectangle((62, y+3, 96, y+14), 2, '#53627E')
    for x in (114, 122, 130):
        p.line((x, 61, x, 187), fill='#A0B3D2', width=2)
    face.alpha_composite(_shell((638, 246), 84, '#FDFEFF', '#9CAED6', '#7F96C2'), (143, 8))
    face.alpha_composite(_shell((639, 237), 78, '#F7FAFF', '#E8EFFC', '#FFFFFF'), (142, 5))
    p.line((249, 8, 249, 238), '#CAD7EE', 3)
    p.line((253, 8, 253, 238), '#FFFFFF', 4)
    # Recessed status light and signal mark
    face.alpha_composite(_shell((78, 25), 12, '#BFCCE1', '#FFFFFF', '#D4DDFA'), (302, 112))
    p.rounded_rectangle((309, 118, 372, 131), 7, '#0952F3')
    p.rounded_rectangle((315, 120, 366, 126), 3, '#3AC8FF')
    face.alpha_composite(icon('wifi', '#3867F7', 107), (575, 67))
    for i in range(5):
        for j in range(3):
            x, y = 720+i*8, 111+j*12
            p.ellipse((x, y, x+4, y+4), '#B2C5EA')
    # Perspective and side-wall shading
    c, s = cos(radians(29)), sin(radians(29))
    face = face.transform((930, 690), Image.Transform.AFFINE,
                          (c, -s, 385-450*c+320*s, s*1.36, c*1.36, 130-1.36*(450*s+320*c)),
                          resample=Image.Resampling.BICUBIC)
    im = Image.new('RGBA', (930, 750))
    mask = face.getchannel('A')
    for offset in range(54, 0, -2):
        wall = Image.new('RGBA', face.size, (176-offset//2, 194-offset//2, 232-offset//4))
        wall.putalpha(mask)
        im.alpha_composite(wall, (0, offset))
    im.alpha_composite(face)
    return im.crop(im.getbbox())


@lru_cache(maxsize=3)
def hero_art(width, height):
    """The image is decorative, all controls and text remain native Tk widgets."""
    im = _gradient((width, height), '#EDF3FF', '#D9E7FF', side=True)
    k = height/208
    cx, cy = width - int(198*k), int(104*k)
    overlay = Image.new('RGBA', im.size)
    p = ImageDraw.Draw(overlay)
    for r, opacity in ((92, 164), (128, 150), (168, 134), (219, 110)):
        r *= k
        p.ellipse((cx-r, cy-r, cx+r, cy+r), outline=(255, 255, 255, opacity), width=max(1, round(k)))
    for ix in range(-13, 15):
        for iy in range(-6, 7):
            x, y = cx+ix*17*k, cy+iy*17*k
            if abs(ix) > 8 or abs(iy) > 4:
                p.ellipse((x-k, y-k, x+k, y+k), fill=(116, 154, 248, 80))
    im.alpha_composite(overlay)
    stick = _stick()
    w = round(236*k)
    stick = stick.resize((w, round(w*stick.height/stick.width)), Image.Resampling.LANCZOS)
    left, top = cx-w//2, cy-stick.height//2-round(4*k)
    shadow = Image.new('RGBA', im.size)
    shadow.paste((48, 80, 172, 114), (left+round(4*k), top+round(16*k),
                                    left+w+round(4*k), top+stick.height+round(16*k)), stick.getchannel('A'))
    im.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(round(14*k))))
    im.alpha_composite(stick, (left, top))
    for x, y, glyph in ((-108, -46, 'wifi'), (113, 48, 'flash')):
        r = round(18*k)
        x, y = round(cx+x*k), round(cy+y*k)
        tile = Image.new('RGBA', (2*r, 2*r))
        ImageDraw.Draw(tile).rounded_rectangle((0, 0, 2*r-1, 2*r-1), round(11*k), fill='#F7FAFF')
        tile.alpha_composite(icon(glyph, BLUE, r), (r//2, r//2))
        im.alpha_composite(tile, (x-r, y-r))
    alpha = Image.new('L', im.size)
    ImageDraw.Draw(alpha).rounded_rectangle((0, 0, width-1, height-1), round(16*k), 255)
    im.putalpha(alpha)
    return im
