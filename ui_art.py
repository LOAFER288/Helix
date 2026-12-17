"""页面自带的矢量图案。用投影绘制螺旋与连接线，缩放时保持清晰。"""

from base64 import b64encode
from functools import lru_cache
from math import cos, sin
from random import Random


def svg_url(svg: str) -> str:
    return "url(data:image/svg+xml;base64," + b64encode(svg.encode()).decode() + ")"


LOGO = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">
<rect width="40" height="40" rx="12" fill="#00796c"/>
<g fill="none" stroke-linecap="round" stroke-width="2.8" transform="rotate(30 20 20)">
<path d="M12 7 C12 20 28 20 28 33" stroke="#b4f5db"/>
<path d="M28 7 C28 20 12 20 12 33" stroke="white"/>
<path d="M17 10h6M18.8 14h2.4M18.8 26h2.4M17 30h6" stroke="white" stroke-width="1.7"/>
</g></svg>"""


@lru_cache(maxsize=1)
def helix() -> str:
    """同一幅图适配登录页及横向搜索区。远端颜色淡，近端附高光。"""
    rng = Random(51)
    paths = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 720 420" fill="none">']
    palettes = [("#edfffe", "#59cbb7", "#007c74"), ("#edffff", "#4fb9bd", "#106776"),
                ("#ffffff", "#c9f8e6", "#66bda8")]
    for i, (light, mid, dark) in enumerate(palettes):
        paths.append(f'<radialGradient id="g{i}" cx=".32" cy=".24" r=".78">'
                     f'<stop stop-color="{light}"/><stop offset=".48" stop-color="{mid}"/>'
                     f'<stop offset="1" stop-color="{dark}"/></radialGradient>')
    # 远景分子和细线。
    for x, y in [(120, 120), (345, 72), (590, 320), (683, 212), (372, 352)]:
        points = [(x + rng.randint(-72, 72), y + rng.randint(-64, 64)) for _ in range(9)]
        for j, (a, b) in enumerate(points):
            c, d = points[j-1]
            if (a-c)**2 + (b-d)**2 < 7300:
                paths.append(f'<path d="M{a} {b}L{c} {d}" stroke="#319f9a" opacity=".19"/>')
            paths.append(f'<circle cx="{a}" cy="{b}" r="{rng.randrange(2, 7)}" fill="url(#g2)" opacity=".72"/>')
    for _ in range(92):
        paths.append(f'<circle cx="{rng.randrange(720)}" cy="{rng.randrange(420)}" '
                     f'r="{rng.choice([1, 1, 1.6, 2.4])}" fill="#40b4a2" opacity=".32"/>')

    def point(t, strand):
        phase = t / 49 + strand * 3.141593
        return (360 + t + 30 * cos(phase), 210 - .46*t + 76*cos(phase) + 14*sin(t/90), sin(phase))

    def line(a, b, width, color, opacity):
        return (f'<path d="M{a[0]:.1f} {a[1]:.1f}L{b[0]:.1f} {b[1]:.1f}" stroke="{color}" '
                f'stroke-width="{width:.1f}" opacity="{opacity:.2f}" stroke-linecap="round"/>')

    def bead(a, radius, color, opacity):
        return (f'<circle cx="{a[0]:.1f}" cy="{a[1]:.1f}" r="{radius:.1f}" '
                f'fill="url(#g{color})" opacity="{opacity:.2f}"/>')

    layers = []
    for t in range(-420, 420, 14):
        a, b = point(t, 0), point(t, 1)
        p = [(a[0]+(b[0]-a[0])*u/6, a[1]+(b[1]-a[1])*u/6) for u in range(7)]
        for j in range(6):
            z = a[2]*(1-(j+.5)/3)
            layers.append((z-.12, line(p[j], p[j+1], 4.3, "#4dbba9" if j<3 else "#44a3ad", .55+.26*z)))
            if j in (1, 3, 5):
                layers.append((z-.07, bead(p[j], 4.5+z, 2 if j==3 else int(j>3), .82+.17*z)))
    for strand in (0, 1):
        for t in range(-420, 420, 7):
            a, b = point(t, strand), point(t+7, strand)
            z = a[2]
            layers.append(((z+b[2])/2-.15, line(a, b, 12+4*z, ("#239b8c", "#167c87")[strand], .68+.28*z)))
            layers.append((z, bead(a, (9.1 if t%14==0 else 6.5)+2.3*z, strand, .79+.21*z)))
    paths.extend(item for _, item in sorted(layers))
    paths.append("</svg>")
    return svg_url("".join(paths))
