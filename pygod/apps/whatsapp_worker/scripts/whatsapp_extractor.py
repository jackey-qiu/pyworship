"""turn a month of whatsapp messages into the bulletin fields, by way of claude code

the church group carries the announcements, the prayer requests and the sunday counts as
loose messages - and often as a picture instead of text: a poster for an event, a photo of
the attendance sheet, a screenshot of a forwarded notice. there is no api key in this, so
the reading and the writing-up is done by claude code in a session, in three steps:

    1. `ccg whatsapp prepare`  unpacks the export into a work folder: one transcript.md
                               with the messages of the window, and the pictures and pdfs
                               under media/, each named in the transcript where it was sent
    2. claude code             reads the transcript and every picture, and writes
                               draft.json next to them (the bulletin-whatsapp skill holds
                               the rules for that)
    3. 'WhatsApp导入' button   loads draft.json into the 月报 tab, for a person to check;
                               only '入库或更新' then stores it, same as typing by hand

`ccg whatsapp check` validates a draft and prints what each field would get.
"""
import io, re, sys, json, shutil, calendar, datetime
from pathlib import Path
import click
from .chat_parser import ChatExport, IMAGE_TYPES, DOCUMENT_TYPES

#pictures are read one by one into the claude code session - a phone photo at full size
#only costs context, the text on a poster is still readable at this size
MAX_IMAGE_SIDE = 2000

content_folder = Path.home() / 'pygodAppData' / 'content_files'
work_root = Path.home() / 'pygodAppData' / 'whatsapp'

#the labels at the head of each attendance line, exactly as the bulletin prints them
#(the full-width space in 日　期 / 奉　献 is on purpose)
RECORD_LABELS = {'lineEdit_dates_1_note': '日　期', 'lineEdit_attendence_note': '成人 / 少儿',
                 'lineEdit_offerings_note': '奉　献', 'lineEdit_dates_2_note': '日　期',
                 'lineEdit_attendence_onsite_note': '福音性查经', 'lineEdit_attendence_online_note': '线上查经班'}

#what draft.json has to look like: key -> (type, keys every element must have)
DRAFT_SHAPE = {'reports': (list, ['text', 'sub_items']),
               'pray_items': (list, None),
               'month_scripture': (str, None),
               'sunday_records': (list, ['date', 'attendance', 'offering']),
               'bible_study_records': (list, ['date', 'gospel', 'online']),
               'review_notes': (list, None)}


def months_around(year, month):
    """the bulletin made in `month` is for the month after it, and reports the month before"""
    next_year, next_month = (year, month+1) if month!=12 else (year+1, 1)
    pre_year, pre_month = (year, month-1) if month!=1 else (year-1, 12)
    return (pre_year, pre_month), (next_year, next_month)

def default_window(year, month):
    """from the first day of the month before to the last day of this one

    the counts of the month before are posted during that month, and the notices for
    the month after mostly go out during this one
    """
    (pre_year, pre_month), _ = months_around(year, month)
    return datetime.date(pre_year, pre_month, 1), datetime.date(year, month, calendar.monthrange(year, month)[1])

def work_folder(year, month):
    return work_root / f'{year}-{month}'

def _read_section(text, tag):
    found = re.search(f'<{tag}>\n(.*?)\n</{tag}>', text, re.S)
    return found.group(1).strip() if found else ''

def style_example(year, month):
    """the 教会通讯 and 代祷 of the latest bulletin made before this one, to copy the tone from"""
    def _key(path):
        found = re.match(r'bulletin_(\d{4})-(\d{1,2})\.txt$', path.name)
        return (int(found.group(1)), int(found.group(2))) if found else None
    earlier = [each for each in content_folder.glob('bulletin_*.txt') if _key(each)!=None and _key(each)<(year, month)]
    if len(earlier)==0:
        return ''
    latest = max(earlier, key=_key)
    text = latest.read_text(encoding='utf-8')
    return (f"（来自 {latest.name}）\n\n### 教会通讯\n{_read_section(text, 'Report')}\n\n"
            f"### 感恩、代祷事项\n{_read_section(text, 'Pray')}\n\n"
            f"### 上月记录\n{_read_section(text, 'LastMonthRecord')}")

def _save_media(data, name, folder):
    """write one attachment into media/, a picture shrunk first when it is very big

    returns the name it was saved under (a shrunk picture becomes a .jpg)
    """
    suffix = Path(name).suffix.lower()
    if suffix in IMAGE_TYPES:
        try:
            from PIL import Image
            img = Image.open(io.BytesIO(data))
            if max(img.size)>MAX_IMAGE_SIDE:
                img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
                name = Path(name).stem + '.jpg'
                img.convert('RGB').save(folder / name, format='JPEG', quality=85)
                return name
        except Exception:
            #cannot be opened here - keep the file as it came, the reader may still manage
            pass
    (folder / name).write_bytes(data)
    return name

def prepare(source, year, month, first_day = None, last_day = None):
    """unpack the export into the month's work folder and write transcript.md

    returns the folder and a few counts. an earlier transcript and media/ of the same
    month are replaced; a draft.json already there is left alone
    """
    window = default_window(year, month)
    first_day = window[0] if first_day==None else first_day
    last_day = window[1] if last_day==None else last_day
    export = ChatExport(source)
    messages = export.between(first_day, last_day)
    if len(messages)==0:
        export.close()
        raise AssertionError(f'{first_day} 到 {last_day} 之间没有消息（导出文件里一共 {len(export.messages)} 条），'
                             '请检查导出文件或日期范围')
    folder = work_folder(year, month)
    media = folder / 'media'
    if media.exists():
        shutil.rmtree(media)
    media.mkdir(parents=True)
    (pre_year, pre_month), (next_year, next_month) = months_around(year, month)
    lines, readable, skipped = [], [], []
    try:
        for message in messages:
            head = f"[{message.time:%Y-%m-%d %H:%M}] {message.sender or '（群组通知）'}:"
            lines.append(f'{head} {message.text}' if message.text!='' else head)
            for name in message.attachments:
                suffix = Path(name).suffix.lower()
                if suffix in IMAGE_TYPES or suffix in DOCUMENT_TYPES:
                    saved = _save_media(export.read_media(name), name, media)
                    lines.append(f'    [{"图片" if suffix in IMAGE_TYPES else "PDF"}] media/{saved}')
                    readable.append(f'media/{saved}')
                else:
                    #voice notes and videos cannot be read in the session
                    lines.append(f'    [附件，无法读取] {name}')
                    skipped.append(name)
    finally:
        export.close()
    header = [f'# WhatsApp 消息：{first_day} 至 {last_day}',
              '',
              f'本期是 **{next_year}年{next_month}月份月报**（在 {year}年{month}月制作）：',
              f'- 教会通讯、代祷事项、每月金句写 **{next_month} 月** 的内容；',
              f'- 主日出席与奉献、查经班出席记录 **{pre_year}年{pre_month}月** 的数字。',
              '',
              f'消息 {len(messages)} 条，需要逐张读的图片和 PDF {len(readable)} 个，'
              f'无法读取的附件 {len(skipped)} 个。']
    if export.media_omitted>0:
        header.append(f'**注意：导出时没有附带媒体，有 {export.media_omitted} 个附件缺失。**')
    text = '\n'.join(header + ['', '## 消息', ''] + lines)
    if len(readable)>0:
        text = text + '\n\n## 图片和 PDF 清单（每个都要读）\n\n' + '\n'.join(f'- {each}' for each in readable)
    if len(skipped)>0:
        text = text + '\n\n## 无法读取的附件（写进 review_notes）\n\n' + '\n'.join(f'- {each}' for each in skipped)
    example = style_example(year, month)
    if example!='':
        text = text + '\n\n## 上一期月报（照它的语气和格式写）\n\n' + example
    (folder / 'transcript.md').write_text(text + '\n', encoding='utf-8')
    return folder, {'messages': len(messages), 'media': len(readable), 'skipped': skipped,
                    'media_omitted': export.media_omitted, 'first_day': str(first_day), 'last_day': str(last_day)}

def check_draft(draft):
    """complain about anything in a draft that does not have the shape the bulletin needs"""
    problems = []
    for key, (kind, item_keys) in DRAFT_SHAPE.items():
        if key not in draft:
            problems.append(f'缺少 {key}')
            continue
        if type(draft[key])!=kind:
            problems.append(f'{key} 应该是 {kind.__name__}')
            continue
        if kind==list:
            for i, each in enumerate(draft[key]):
                if item_keys==None and type(each)!=str:
                    problems.append(f'{key}[{i}] 应该是文字')
                elif item_keys!=None and (type(each)!=dict or any(k not in each for k in item_keys)):
                    problems.append(f'{key}[{i}] 需要 {item_keys}')
    return problems

def load_draft(path):
    #utf-8-sig: a draft touched up in notepad comes back with a BOM in front
    try:
        draft = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except json.JSONDecodeError as e:
        raise ValueError(f'草稿不是有效的 JSON：{e}')
    if type(draft)!=dict:
        raise ValueError('草稿最外层应该是 {…}')
    problems = check_draft(draft)
    if len(problems)>0:
        raise ValueError('草稿格式不对：' + '；'.join(problems))
    return draft

def to_widget_texts(draft):
    """the draft as the text each 月报 widget should hold, keyed by widget name

    a part the chat had nothing for is left out, so its widget keeps what it has
    """
    fields = {}
    lines = []
    for item in draft['reports']:
        lines.append(item['text'])
        lines.extend(item['sub_items'])
    if len(lines)>0:
        fields['textEdit_reports_note'] = '\n'.join(lines)
    if len(draft['pray_items'])>0:
        fields['textEdit_prays_note'] = '\n'.join(draft['pray_items'])
    if draft['month_scripture'].strip()!='':
        fields['textEdit_month_scripture_note'] = draft['month_scripture'].strip()
    def _row(widget, values):
        return RECORD_LABELS[widget] + ',' + ','.join(values)
    sunday = draft['sunday_records']
    if len(sunday)>0:
        fields['lineEdit_dates_1_note'] = _row('lineEdit_dates_1_note', [each['date'] for each in sunday])
        fields['lineEdit_attendence_note'] = _row('lineEdit_attendence_note', [each['attendance'] for each in sunday])
        fields['lineEdit_offerings_note'] = _row('lineEdit_offerings_note', [each['offering'] for each in sunday])
    study = draft['bible_study_records']
    if len(study)>0:
        fields['lineEdit_dates_2_note'] = _row('lineEdit_dates_2_note', [each['date'] for each in study])
        fields['lineEdit_attendence_onsite_note'] = _row('lineEdit_attendence_onsite_note', [each['gospel'] for each in study])
        fields['lineEdit_attendence_online_note'] = _row('lineEdit_attendence_online_note', [each['online'] for each in study])
    return fields


def offering_line(weekly, dates = None):
    """the 奉　献 line of the bulletin from the finance record's weekly_offering_note

    `weekly` is '7月5日:707.89,7月12日:232.20,...' as the excel import stores it.
    `dates` are the sundays of the attendance line ('7月5日', ...): the amounts are put
    in that order, '?' where the finance record has no amount for a date. without dates
    every stored week goes in. returns None when the record holds no weeks at all
    (an older record shows '0' or nothing there)
    """
    amounts = {}
    for each in (weekly or '').split(','):
        if ':' not in each:
            continue
        day, value = each.split(':', 1)
        try:
            #no thousands separator: the bulletin splits this line on commas, so
            #'4,146.79' would come out as two cells
            amounts[day.strip()] = f'{float(value):.2f} €'
        except ValueError:
            continue
    if len(amounts)==0:
        return None
    dates = list(amounts) if not dates else dates
    return RECORD_LABELS['lineEdit_offerings_note'] + ',' + ','.join(amounts.get(each.strip(), '?') for each in dates)

@click.group(name='whatsapp')
def whatsapp():
    '''draft the bulletin fields from a whatsapp chat export, with claude code'''
    #piped output on windows goes out in the ansi code page, which has no chinese -
    #the first character of a field would crash the command
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')

@whatsapp.command(name='prepare')
@click.argument('export_file', type=click.Path(exists=True))
@click.option('--year', type=int, required=True, help='year the bulletin is made in (same as the 月报 tab)')
@click.option('--month', type=int, required=True, help='month the bulletin is made in (same as the 月报 tab)')
@click.option('--since', default=None, help='first day to read, yyyy-mm-dd (default: first day of the month before)')
@click.option('--until', default=None, help='last day to read, yyyy-mm-dd (default: last day of the month)')
def prepare_cmd(export_file, year, month, since, until):
    '''unpack the export (.zip with media) into transcript.md + media/ for claude code'''
    first_day = datetime.date.fromisoformat(since) if since else None
    last_day = datetime.date.fromisoformat(until) if until else None
    try:
        folder, stats = prepare(export_file, year, month, first_day, last_day)
    except AssertionError as e:
        raise click.ClickException(str(e))
    click.echo(json.dumps(stats, ensure_ascii=False, indent=2))
    click.echo(f'transcript: {folder / "transcript.md"}')
    click.echo(f'draft goes to: {folder / "draft.json"}')

@whatsapp.command(name='check')
@click.argument('draft_file', type=click.Path(exists=True))
def check_cmd(draft_file):
    '''validate a draft.json and print what each 月报 field would get'''
    try:
        draft = load_draft(draft_file)
    except ValueError as e:
        raise click.ClickException(str(e))
    for widget, text in to_widget_texts(draft).items():
        click.echo(f'\n== {widget}\n{text}')
    if len(draft['review_notes'])>0:
        click.echo('\n== 需要人工核对')
        for each in draft['review_notes']:
            click.echo(f'- {each}')

if __name__ == '__main__':
    whatsapp()
