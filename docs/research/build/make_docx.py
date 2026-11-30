"""Build RESEARCH_DIRECTIONS.docx with the standard library only (no python-docx on this VM).
usage: python3 make_docx.py <figures dir> <results.json> <out.docx>"""
import json
import re
import struct
import sys
import zipfile
from datetime import date
from xml.sax.saxutils import escape

FIGS, RESULTS, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
ROWS = {r['name'].split(' (')[0]: r for r in json.load(open(RESULTS))['rows']}
BASE = ROWS['Today']


def pct(row, key):
    return f"{100 * (row[key] / BASE[key] - 1):+.0f}%".replace('-', '−')


def test_line(name):
    r = ROWS.get(name)
    if not r:
        return 'Not run yet.'
    n = min(r['n'], BASE['n'])
    return (f"2,000 robots, 4 spines: route changes per leaf **{pct(r, 'changes')}**, UPDATEs **{pct(r, 'updates')}**, "
            f"time to converge **{pct(r, 'conv_s')}**, bgpd CPU **{pct(r, 'cpu_s')}** "
            f"({'1 run' if n == 1 else f'average of {n} runs'} each; every leaf right at the end).")
BLUE, MUTED = '2F6FDE', '66758A'
TEXT_W = 9360  # 6.5 in in DXA (US Letter, 1 in margins)

body, media = [], []


def runs(s, size=None, color=None):
    """**bold** spans, everything else plain."""
    out = []
    for i, part in enumerate(re.split(r'\*\*', s)):
        if not part:
            continue
        rpr = ('<w:b/>' if i % 2 else '') + (f'<w:color w:val="{color}"/>' if color else '') + (f'<w:sz w:val="{size}"/>' if size else '')
        out.append(f'<w:r>{"<w:rPr>" + rpr + "</w:rPr>" if rpr else ""}<w:t xml:space="preserve">{escape(part)}</w:t></w:r>')
    return ''.join(out)


def link(text, url):
    rid = f'rIdL{len(links) + 1}'; links.append((rid, url))
    return (f'<w:hyperlink r:id="{rid}"><w:r><w:rPr><w:color w:val="{BLUE}"/><w:u w:val="single"/></w:rPr>'
            f'<w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:hyperlink>')


links = []


def p(s='', style=None, size=None, color=None, after=None, keep=False, raw=None):
    ppr = (f'<w:pStyle w:val="{style}"/>' if style else '') + ('<w:keepNext/>' if keep else '') + (f'<w:spacing w:after="{after}"/>' if after is not None else '')
    body.append(f'<w:p>{"<w:pPr>" + ppr + "</w:pPr>" if ppr else ""}{raw if raw is not None else runs(s, size, color)}</w:p>')


def h1(s): p(s, 'Heading1', keep=True)
def h2(s): p(s, 'Heading2', keep=True)


def bullet(s, raw=None):
    body.append(f'<w:p><w:pPr><w:pStyle w:val="ListParagraph"/><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
                f'<w:spacing w:after="60"/></w:pPr>{raw if raw is not None else runs(s)}</w:p>')


def png_size(path):
    with open(path, 'rb') as f:
        head = f.read(24)
    return struct.unpack('>II', head[16:24])


def image(name, width_in=6.5):
    path = f'{FIGS}/{name}'
    w, h = png_size(path)
    media.append((name, path))
    rid = f'rIdM{len(media)}'
    cx = int(width_in * 914400); cy = int(cx * h / w); n = len(media)
    body.append(
        f'<w:p><w:pPr><w:spacing w:before="120" w:after="160"/><w:jc w:val="center"/></w:pPr><w:r><w:drawing>'
        f'<wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{cx}" cy="{cy}"/><wp:docPr id="{n}" name="Figure {n}"/>'
        f'<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic>'
        f'<pic:nvPicPr><pic:cNvPr id="{n}" name="{name}"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        f'</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>')


def table(rows, widths, head_fill='EAF0FB'):
    assert sum(widths) == TEXT_W
    grid = ''.join(f'<w:gridCol w:w="{w}"/>' for w in widths)
    out = [f'<w:tbl><w:tblPr><w:tblW w:w="{TEXT_W}" w:type="dxa"/>'
           '<w:tblBorders><w:top w:val="single" w:sz="4" w:color="D5DBE3"/><w:bottom w:val="single" w:sz="4" w:color="D5DBE3"/>'
           '<w:insideH w:val="single" w:sz="4" w:color="D5DBE3"/></w:tblBorders><w:tblLayout w:type="fixed"/>'
           '<w:tblCellMar><w:top w:w="70" w:type="dxa"/><w:left w:w="100" w:type="dxa"/><w:bottom w:w="70" w:type="dxa"/><w:right w:w="100" w:type="dxa"/></w:tblCellMar>'
           f'</w:tblPr><w:tblGrid>{grid}</w:tblGrid>']
    for i, row in enumerate(rows):
        out.append('<w:tr>' + ('<w:trPr><w:tblHeader/></w:trPr>' if i == 0 else ''))
        for cell, w in zip(row, widths):
            shade = f'<w:shd w:val="clear" w:color="auto" w:fill="{head_fill}"/>' if i == 0 else ''
            txt = f'**{cell}**' if i == 0 else cell
            out.append(f'<w:tc><w:tcPr><w:tcW w:w="{w}" w:type="dxa"/>{shade}</w:tcPr>'
                       f'<w:p><w:pPr><w:spacing w:after="0"/></w:pPr>{runs(txt, 19)}</w:p></w:tc>')
        out.append('</w:tr>')
    out.append('</w:tbl>')
    body.append(''.join(out))
    p('', after=60)


def facts(pairs):
    """Label: text lines, label in blue bold."""
    for label, s in pairs:
        body.append(f'<w:p><w:pPr><w:spacing w:after="60"/><w:ind w:left="1300" w:hanging="1300"/></w:pPr>'
                    f'<w:r><w:rPr><w:b/><w:color w:val="{BLUE}"/></w:rPr><w:t xml:space="preserve">{escape(label)}</w:t></w:r>'
                    f'<w:r><w:tab/></w:r>{runs(s)}</w:p>')


# ======================= content =======================
p('Fewer messages per robot move', 'Title')
p(f'Four research directions for the warehouse EVPN control plane  ·  FRR capstone  ·  {date.today():%d %b %Y}', color=MUTED, after=240)

h1('The problem')
bullet('Every robot move makes **each leaf** process **2 routes × 2 updates × S spines** (advertise the new place, withdraw the old, one copy per spine). BMP counted this exactly.')
bullet('Large warehouse (50,000 robots, 4 spines, 3 moves/min): **40,000 route changes/s per leaf**. A 4,000-leaf, 1,000-spine design: **800,000/s**, 6× the best published router rate.')
bullet('The spines multiply the **CPU** work (BGP reads every copy), not the **switch chip** work: BGP keeps the best copy and writes just 2 hardware entries per move. So the bottleneck is BGP processing, not hardware installs (5,000/s in the large warehouse against ~25,000/s).')
bullet('When BGP falls behind (3–16 s in our lab), silent robots end up on the wrong leaf for good (finding 10). Fewer messages means less lag, so fewer stuck robots.')
image('fig1_multiplier.png')

h1('Four directions at a glance')
table([['#', 'Direction', 'What it cuts', 'Expected gain', 'Work'],
       ['1', 'EVPN sessions to 2 spines only', 'S copies → 2', f"2× at 4 spines (lab: UPDATEs {pct(ROWS['EVPN to 2 spines'], 'updates')}), 500× at 1,000", 'Config'],
       ['2', 'Slimmer NLRI', '2 routes × 2 updates → 1 × 1', f"Up to 4× (lab, shared RD: changes {pct(ROWS['Shared RD'], 'changes')})", 'Config + small C change'],
       ['3', 'Batch on the spines', 'UPDATE messages', '10–17× fewer (measured)', 'Config'],
       ['4', 'Zones: nearby access points on one leaf', 'Moves that reach BGP', '5–10×', 'Network design']],
      [500, 2700, 2200, 2560, 1400])

h1('Tested in the lab tonight (Directions 1 and 2a)')
p('Both are config only, so they run on unmodified FRR. Each robot moved once; BMP counted every route each leaf received.')
image('fig6_labtest.png')
o2, rd, both = ROWS['EVPN to 2 spines'], ROWS['Shared RD'], ROWS.get('Both')
p(f"**EVPN to 2 spines wins on every measure**: route changes {pct(o2, 'changes')}, UPDATEs {pct(o2, 'updates')}, "
  f"converged in {o2['conv_s']:.0f} s instead of {BASE['conv_s']:.0f} s. "
  f"**Shared RD cuts route changes ({pct(rd, 'changes')})** but each leaf still gets 4 copies of every advertisement, so its time saving is within run-to-run noise."
  + (f" **Both together: route changes {pct(both, 'changes')}, UPDATEs {pct(both, 'updates')}, converged in {both['conv_s']:.0f} s.**" if both else ''), after=60)
counts = ', '.join('{} {}'.format(k, r['n']) for k, r in ROWS.items())
p(f"Runs per setting: {counts}. The baseline took "
  f"{' and '.join(f'{v:.0f}' for v in BASE['conv_s_all'])} s to converge, so small time differences are noise.", color=MUTED, size=18)

# ---- 1
h1('1. Stop paying once per spine')
p('**Idea.** Run the EVPN sessions to 2 spines (or 2 route servers), not all of them. Traffic still uses every spine; only the control plane narrows.')
image('fig2_peering.png')
facts([('Cuts', 'S copies → 2. Route changes **and** stored routes per leaf: half at 4 spines, 500× fewer at 1,000.'),
       ('Our test', test_line('EVPN to 2 spines')),
       ('Why safe', 'A VXLAN packet goes to the remote leaf’s VTEP address, reached over the underlay through every spine. EVPN routes only say which leaf has the robot.'),
       ('Next', 'The same with 2 iBGP route reflectors (a common vendor design). Fail one of the 2 spines mid-churn and time recovery.'),
       ('Risk', 'The 2 spines become the control-plane failure domain. Losing both stops new moves, not traffic.'),
       ('C code', 'None.')])

# ---- 2
h1('2. Slimmer NLRI: one route, one update per move')
image('fig3_nlri.png')
h2('2a. Shared route distinguisher (config)')
p('Every leaf uses the same RD for the VNI, so a robot’s route has **one key fabric-wide**. The new leaf’s route (higher MAC-mobility sequence) replaces the old one at each spine; the old leaf’s withdraw then changes nothing. FRR already compares the sequence in best-path selection.')
facts([('Cuts', '2 updates per route → 1.'),
       ('Our test', test_line('Shared RD') + ' The time and CPU savings are within run-to-run noise. Withdrawals per leaf fell from 16,000 to 3,000–4,000: the MAC-only ones vanished, some MAC+IP ones still get through (not yet traced).'),
       ('Risk', 'RFC 7432bis asks for a unique RD per MAC-VRF, mainly for multihomed (ESI) hosts. Robots are single-homed. Re-run the finding-10 race with it: a spine now keeps one path per robot, so a late update with a higher sequence replaces the right one everywhere at once.')])
h2('2b. Drop the MAC-only route (small C change)')
p('Each robot has a MAC-only route and a MAC+IP route. **RFC 9721 (2025) makes the MAC-only route optional** when a MAC+IP route exists. FRR has no knob: it always sends both.')
facts([('Cuts', '2 routes per robot → 1: halves route changes and stored routes.'),
       ('C change', 'zebra skips the MAC-only add/delete to bgpd while the MAC has a local IP neighbour, and sends it again if the neighbour goes away.'),
       ('Risk', 'A robot whose ARP entry ages out needs its MAC-only route back (the reason vendors keep both).')])

# ---- 3
h1('3. Batch on the spines')
p('**Idea.** Let each spine wait a moment and pack many route changes into one UPDATE. FRR’s default advertisement interval is 0 s.')
image('fig4_batching.png')
facts([('Measured', 'A 1 s wait: **90% fewer UPDATEs at 4 spines, 94% at 6**. Convergence also got faster (34 → 24 s, 81 → 34 s) because bgpd was less overloaded.'),
       ('Why 0 s', 'With no wait, a single move goes out at once: the lowest delay when the fabric is quiet. The wait only pays off when many robots move together, which is exactly the warehouse case.'),
       ('Research', 'An adaptive wait: 0 s when quiet, up to ~1 s under churn. Compare with FRR’s update-group coalesce timer.'),
       ('Risk', 'Each move can wait up to the interval, and a longer wait widens the finding-10 race. Pair it with Direction 1 or 2, or with robots sending a frame every second.'),
       ('C code', 'A static wait is config. An adaptive wait is a small bgpd change.')])

# ---- 4
h1('4. Make most moves invisible to BGP')
p('**Idea.** Wire neighbouring access points to the same leaf. A move between them only changes the bridge port, and zebra does not tell BGP (checked in zebra_evpn_mac.c).')
image('fig5_zones.png')
facts([('Cuts', 'Share of moves that reach BGP: about 1/k for k×k zones: 20% at 25 APs per leaf, 10% at 100.'),
       ('Extreme', 'Centrally switched Wi-Fi (CAPWAP to a wireless controller): the fabric sees no moves at all, but all traffic goes through the controller.'),
       ('Next', 'Add a same-leaf move to the lab and confirm 0 UPDATEs; replay warehouse robot paths over an AP grid to measure the real crossing share.'),
       ('Risk', 'Bigger zones put more robots on one leaf (MAC table ~40k on a typical leaf). Does nothing for a design with 1 AP per leaf.')])

# ---- combined
h1('Combined effect (route changes per leaf per second)')
table([['Design', 'Today', '+ Dir 1', '+ Dir 2 (both)', '+ Dir 4 (k = 5)'],
       ['Large warehouse, 4 spines', '40,000', '20,000', '5,000', '1,000'],
       ['4,000 leaves, 1,000 spines', '800,000', '1,600', '400', 'n/a']],
      [2860, 1500, 1500, 1750, 1750])
p('Projected from the model; Directions 1 and 2a together already measured ' + (pct(both, 'changes') if both else '') + ' route changes in the lab. Direction 3 then divides the UPDATE **messages** carrying these changes by another 10× or more.', color=MUTED)

h1('Where to start')
bullet('**Direction 1 first**: config only, and the biggest measured win. Next: repeat with robot traffic, more spines, and a spine failure.')
bullet('**Direction 2a** next to it: cheap, but check it against the finding-10 race before relying on it.')
bullet('**Direction 3**: already measured. The open question is the latency cost and the finding-10 race.')
bullet('**Direction 2b** is the one C change worth proposing upstream, backed by RFC 9721.')
bullet('Not a message problem but needed at warehouse rates: FRR’s duplicate detection (5 moves in 180 s) flags every robot moving twice a minute or more; robots that send one frame a second avoid the silent-robot race.')

h1('Sources')
for text_, url in [('RFC 9721: Extended mobility procedures for EVPN-IRB (MAC-only route optional)', 'https://www.rfc-editor.org/rfc/rfc9721.html'),
                   ('RFC 7432bis draft: RD unique per MAC-VRF', 'https://datatracker.ietf.org/doc/html/draft-ietf-bess-rfc7432bis'),
                   ('ipspace: EVPN designs with route reflectors (one copy per spine)', 'https://blog.ipspace.net/2024/09/evpn-designs-ibgp-rr/'),
                   ('ipspace: EVPN eBGP over eBGP design', 'https://blog.ipspace.net/2024/10/evpn-designs-ebgp-ebgp/'),
                   ('ipspace: LISP vs EVPN mobility in campus networks', 'https://blog.ipspace.net/2024/04/mobility-campus-networks-lisp-evpn/'),
                   ('Cisco: wireless traffic flow (CAPWAP central switching)', 'https://community.cisco.com/t5/wireless-mobility-knowledge-base/wireless-traffic-flow-demystified/ta-p/4950975'),
                   ('Cisco NCS5500 FIB programming speed (router rates)', 'https://xrdocs.io/ncs5500/tutorials/ncs5500-fib-programming-speed')]:
    bullet('', raw=link(text_, url))
p('Lab numbers: tests/topotests/bgp_evpn_capstone (CONTROL_PLANE_FINDINGS.md, campaigns/lists/research/churn-reduction.list, the Route churn page).', color=MUTED, size=18)

# ======================= package =======================
NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
      'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"')
document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {NS}><w:body>{"".join(body)}'
            '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1300" w:right="1440" w:bottom="1300" w:left="1440" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>'
            '</w:body></w:document>')
font = '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri" w:eastAsia="Calibri"/>'
styles = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:docDefaults><w:rPrDefault><w:rPr>{font}<w:color w:val="1F2A37"/><w:sz w:val="22"/><w:szCs w:val="22"/><w:lang w:val="en-US"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:spacing w:before="0" w:after="60"/></w:pPr><w:rPr>{font}<w:b/><w:sz w:val="48"/><w:szCs w:val="48"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:keepNext/><w:spacing w:before="320" w:after="100"/><w:outlineLvl w:val="0"/></w:pPr><w:rPr>{font}<w:b/><w:color w:val="{BLUE}"/><w:sz w:val="32"/><w:szCs w:val="32"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:keepNext/><w:spacing w:before="200" w:after="80"/><w:outlineLvl w:val="1"/></w:pPr><w:rPr>{font}<w:b/><w:sz w:val="25"/><w:szCs w:val="25"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/><w:basedOn w:val="Normal"/><w:pPr><w:ind w:left="720"/></w:pPr></w:style>
<w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/><w:tblPr><w:tblInd w:w="0" w:type="dxa"/><w:tblCellMar><w:top w:w="0" w:type="dxa"/><w:left w:w="108" w:type="dxa"/><w:bottom w:w="0" w:type="dxa"/><w:right w:w="108" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>
</w:styles>'''
numbering = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="hybridMultilevel"/><w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="•"/><w:lvlJc w:val="left"/>
<w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/></w:rPr></w:lvl></w:abstractNum>
<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>'''
rels_doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rIdS" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '<Relationship Id="rIdN" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>'
            + ''.join(f'<Relationship Id="rIdM{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/{n}"/>' for i, (n, _) in enumerate(media))
            + ''.join(f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="{escape(u)}" TargetMode="External"/>' for rid, u in links)
            + '</Relationships>')
content_types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                 '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                 '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
                 '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                 '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
                 '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
                 '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
                 '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/></Types>')
rels_root = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
             '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
             '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
             '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/></Relationships>')
core = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        '<dc:title>Fewer messages per robot move</dc:title></cp:coreProperties>')
app = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
       '<Application>make_docx.py</Application></Properties>')
with zipfile.ZipFile(OUT, 'w', zipfile.ZIP_DEFLATED) as z:
    z.writestr('[Content_Types].xml', content_types); z.writestr('_rels/.rels', rels_root)
    z.writestr('word/document.xml', document); z.writestr('word/styles.xml', styles); z.writestr('word/numbering.xml', numbering)
    z.writestr('word/_rels/document.xml.rels', rels_doc); z.writestr('docProps/core.xml', core); z.writestr('docProps/app.xml', app)
    for n, path in media:
        z.write(path, f'word/media/{n}')
print('wrote', OUT, len(body), 'blocks', len(media), 'images')
