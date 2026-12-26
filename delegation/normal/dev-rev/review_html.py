"""Check the local report before DEV approval or EXP publication."""
from html.parser import HTMLParser
import re

from featssship import git


def check_styles(css):
    css = css.lower()
    if re.search(r'display\s*:\s*none|visibility\s*:\s*hidden', css):
        raise ValueError('Show all details in the HTML report.')
    urls = re.findall(r'''url\(\s*["']?([^"')]+)''', css)
    if '@import' in css or any(not url.startswith(('data:', '#')) for url in urls):
        raise ValueError('Embed styles, fonts and images in the HTML report.')


def embedded(url, kind):
    return re.match(rf'data:{kind}/[^,]+,\s*\S', (url or '').strip(), re.I)


def svg_drawing(tag, attrs):
    if tag == 'image':
        return embedded(attrs.get('href') or attrs.get('xlink:href'), 'image')
    if tag == 'line':
        return any(attrs.get(axis + '1', '0') != attrs.get(axis + '2', '0') for axis in 'xy')
    geometry = {'path': ('d',), 'polyline': ('points',), 'polygon': ('points',),
                'rect': ('width', 'height'), 'circle': ('r',), 'ellipse': ('rx', 'ry')}
    return tag in geometry and all((attrs.get(key) or '').strip() not in ('', '0') for key in geometry[tag])


class ReviewPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = set()
        self.containers = set()
        self.visual = self.findings = False
        self.section = self.href = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if 'hidden' in attrs or (tag == 'details' and 'open' not in attrs):
            raise ValueError('Show all details in the HTML report.')
        if tag in ('style', 'script', 'title', 'a'):
            self.section = tag
        if tag == 'a':
            self.href = attrs.get('href')
        resources = [attrs.get('src'), attrs.get('poster'), attrs.get('srcset')]
        if tag == 'object':
            resources.append(attrs.get('data'))
        if tag != 'a':
            resources.extend([attrs.get('href'), attrs.get('xlink:href')])
        if any(url and not url.strip().lower().startswith(('data:', '#')) for url in resources):
            raise ValueError('Embed all visual evidence, styles and scripts in the HTML report.')
        check_styles(attrs.get('style') or '')
        if tag in ('table', 'td', 'th', 'svg', 'text', 'defs', 'video'):
            self.containers.add(tag)
        if (tag == 'img' and embedded(attrs.get('src'), 'image')
                or tag == 'video' and embedded(attrs.get('poster'), 'image')
                or tag in ('video', 'source') and 'video' in self.containers and embedded(attrs.get('src'), 'video')
                or tag == 'meter' and attrs.get('value')
                or 'svg' in self.containers and 'defs' not in self.containers and svg_drawing(tag, attrs)):
            self.visual = True

    def handle_endtag(self, tag):
        self.containers.discard(tag)
        if tag == self.section:
            self.section = None

    def handle_data(self, data):
        if self.section == 'style':
            check_styles(data)
        elif self.section == 'a' and data.strip():
            self.links.add(self.href)
        elif self.section is None and data.strip():
            self.findings = True
            if ('table' in self.containers and self.containers.intersection(('td', 'th'))
                    or {'svg', 'text'} <= self.containers and 'defs' not in self.containers):
                self.visual = True


def read_report(report, target, previous):
    if not report.is_file() or report.suffix.lower() not in ('.html', '.htm') or report.name.endswith('-state.html'):
        raise ValueError('Supply a local HTML review report with --report PATH.')
    if previous and str(report) != previous:
        raise ValueError('Update the same HTML report at ' + previous)
    if any((folder / '.git').exists() for folder in report.parents) and git(report.parent, 'ls-files', '--', '.'):
        raise ValueError('Write the HTML report in an untracked local results folder.')
    content = report.read_text(encoding='utf-8')
    page = ReviewPage()
    page.feed(content)
    page.close()
    if target not in page.links:
        raise ValueError(f'The HTML report must link to {target}.')
    if not page.findings or not page.visual:
        raise ValueError('Include findings and visible evidence in the HTML report. Use populated table cells, '
                         'an inline SVG drawing or embedded media. Include a rendered image for canvas charts.')
    return content
