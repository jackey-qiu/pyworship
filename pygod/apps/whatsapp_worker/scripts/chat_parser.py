"""read a whatsapp chat export ("export chat -> attach media")

the export is a .zip holding one .txt with the messages plus every picture, pdf and
voice note that was sent, each under its own file name. the .txt is written in the
phone's language and date format, and android and iphone lay the lines out differently:

    android  24.10.26, 14:23 - 吴牧师: 本周五查经暂停
    iphone   [24.10.26, 14:23:05] 吴牧师: 本周五查经暂停

so nothing here keys on wording. a line opens a new message when it starts with a date
and a time; any other line belongs to the message above it. an attachment is found by
its file name, which is the same in every language, rather than by the 'file attached' /
'Datei angehängt' / '<attached: ...>' text around it.
"""
import re, zipfile, datetime
from pathlib import Path

IMAGE_TYPES = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png',
               '.webp': 'image/webp', '.gif': 'image/gif'}
DOCUMENT_TYPES = {'.pdf': 'application/pdf'}

#the phone puts these invisible direction marks and narrow spaces in front of
#attachment lines and inside '2:23 PM' - drop them before matching anything
_invisible = dict.fromkeys(map(ord, '‎‏‪‬﻿'), None)
_spaces = {ord(' '): ' ', ord(' '): ' '}

_header = re.compile(
    r'^\[?(?P<date>\d{1,4}[./-]\d{1,2}[./-]\d{1,4}),?\s+'
    r'(?P<time>\d{1,2}[:.]\d{2}(?:[:.]\d{2})?(?:\s?[APap]\.?\s?[Mm]\.?)?)\]?'
    r'\s*(?:-\s+)?(?P<rest>.*)$')
_file_name = re.compile(r'[\w\-.()]+\.[A-Za-z0-9]{2,5}')
#'<Media omitted>' / '<Medien ausgeschlossen>' - the export was made without media
_omitted = re.compile(r'^<[^<>:]+>$')


class Message(object):
    def __init__(self, time, sender, text, attachments):
        self.time = time
        self.sender = sender
        self.text = text
        self.attachments = attachments

    def __repr__(self):
        return f'Message({self.time:%Y-%m-%d %H:%M}, {self.sender}, {self.text[:20]!r}, {self.attachments})'


class ChatExport(object):
    """one exported chat: the parsed messages, plus access to the media files

    `source` is the .zip whatsapp writes, the folder it was unpacked into, or just the
    .txt on its own (then there is no media to read).
    """
    def __init__(self, source, day_first = None):
        self.source = Path(source)
        assert self.source.exists(), f'The export {self.source} is not existing!'
        self._zip = None
        self.media = {}
        if self.source.suffix.lower()=='.zip':
            self._zip = zipfile.ZipFile(self.source)
            entries = [each for each in self._zip.namelist() if not each.endswith('/')]
            texts = [each for each in entries if each.lower().endswith('.txt')]
            #a media file can itself be a .txt, so the chat is the biggest one
            chat = max(texts, key=lambda each: self._zip.getinfo(each).file_size) if texts else None
            assert chat!=None, 'There is no chat .txt in the export'
            raw = self._zip.read(chat)
            self.media = {Path(each).name: each for each in entries if each!=chat}
        elif self.source.is_dir():
            texts = sorted(self.source.glob('*.txt'), key=lambda each: each.stat().st_size)
            assert len(texts)>0, 'There is no chat .txt in the folder'
            chat = texts[-1]
            raw = chat.read_bytes()
            self.media = {each.name: each for each in self.source.iterdir() if each.is_file() and each!=chat}
        else:
            raw = self.source.read_bytes()
        self.lines = raw.decode('utf-8-sig', errors='replace').translate(_invisible).translate(_spaces).splitlines()
        self.day_first = self._guess_day_first() if day_first==None else day_first
        self.media_omitted = 0
        self.messages = self._parse()

    def _guess_day_first(self):
        #'03/04/26' could be either way round. a first number above 12 can only be a day,
        #a second number above 12 can only be a day the other way round. a dotted date is
        #always day first, and so is anything that cannot be told apart (the church is in
        #germany)
        for line in self.lines:
            found = _header.match(line)
            if found==None:
                continue
            date = found.group('date')
            if '.' in date:
                return True
            parts = [int(each) for each in re.split(r'[./-]', date)]
            if len(str(parts[0]))==4:
                return False
            if parts[0]>12:
                return True
            if parts[1]>12:
                return False
        return True

    def _parse_time(self, date, time):
        fields = re.split(r'[./-]', date)
        parts = [int(each) for each in fields]
        if len(fields[0])==4:
            year, month, day = parts
        elif self.day_first:
            day, month, year = parts
        else:
            month, day, year = parts
        if year<100:
            year = year + 2000
        meridiem = re.search(r'([APap])\.?\s?[Mm]', time)
        clock = [int(each) for each in re.findall(r'\d+', time)]
        hour, minute = clock[0], clock[1]
        if meridiem!=None:
            hour = hour % 12 + (12 if meridiem.group(1).lower()=='p' else 0)
        return datetime.datetime(year, month, day, hour, minute)

    def _parse(self):
        messages = []
        for line in self.lines:
            found = _header.match(line)
            time = None
            if found!=None:
                try:
                    time = self._parse_time(found.group('date'), found.group('time'))
                except ValueError:
                    #looked like a date but is not one - treat it as text
                    time = None
            if time!=None:
                rest = found.group('rest')
                #'name: text' - a line without the colon is whatsapp's own notice
                #(someone joined, the group was renamed ...) and carries no sender
                sender, text = rest.split(': ', 1) if ': ' in rest else ('', rest)
                messages.append(Message(time, sender.strip(), '', []))
                line = text
            elif len(messages)==0:
                continue
            self._add_line(messages[-1], line)
        for each in messages:
            each.text = each.text.strip()
        return messages

    def _add_line(self, message, line):
        names = [each for each in _file_name.findall(line) if each in self.media]
        if len(names)>0:
            #the line only announces the file - any caption follows on its own line
            message.attachments.extend(names)
            return
        if _omitted.match(line.strip()) and message.text=='':
            self.media_omitted = self.media_omitted + 1
        message.text = message.text + '\n' + line

    def between(self, first_day, last_day):
        """the messages sent from first_day to last_day, both included"""
        return [each for each in self.messages if first_day<=each.time.date()<=last_day]

    def read_media(self, name):
        if self._zip!=None:
            return self._zip.read(self.media[name])
        return Path(self.media[name]).read_bytes()

    def close(self):
        if self._zip!=None:
            self._zip.close()
