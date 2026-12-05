"""Local pseudonymisation boundary. Original documents remain local; no reversible map is exported."""
from __future__ import annotations
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from pathlib import Path


class PrivacyError(RuntimeError):
    def __init__(self):
        super().__init__('Проверка персональных данных не выполнена. Внешняя отправка заблокирована.')


TOKEN = re.compile(r'\[PII_[A-Z]+_[0-9a-f]{24}\]')
PERSON_FIELD = re.compile(r'^(?:фио|ф\.и\.о\.|author|last_modified_by|lastmodifiedby|creator|автор|ответственный|исполнитель|контактное лицо|user|проверил|согласовал)$', re.I)
FIELD_KIND = {'email':'EMAIL', 'e-mail':'EMAIL', 'телефон':'PHONE', 'phone':'PHONE', 'mobile':'PHONE',
              'паспорт':'PASSPORT', 'passport':'PASSPORT', 'снилс':'SNILS', 'snils':'SNILS'}
PATTERNS = [
    ('PERSON', re.compile(r'\b[А-ЯЁ][а-яё-]+\s+[А-ЯЁ]\.\s?[А-ЯЁ]\.')),
    ('PHONE', re.compile(r'(?<![\w\d])\+\d(?:[ \t().-]*\d){6,14}(?!\d)')),
    ('PASSPORT', re.compile(r'(?i)(?:паспорт|passport)(?:\s+РФ)?\s*[:№]?\s*(\d{4}\s?\d{6})(?!\d)')),
    ('SNILS', re.compile(r'(?i)(?:СНИЛС|SNILS)\s*[:№]?\s*(\d{11})(?!\d)')),
    ('EMAIL', re.compile(r'(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-zА-Яа-яЁё]{2,}(?![\w-]|\.[\w-])')),
    ('SNILS', re.compile(r'(?<!\d)\d{3}[- ]\d{3}[- ]\d{3}[ -]\d{2}(?!\d)')),
    ('PASSPORT', re.compile(r'(?<!\d)\d{2}\s?\d{2}\s+\d{6}(?!\d)')),
    ('PHONE', re.compile(r'(?<![\w\d])(?:\+7|8)[ \t(.-]*(?:\d[ \t().-]*){9}\d(?!\d)')),
    ('PERSON', re.compile(r'\b[А-ЯЁ][а-яё-]+\s+[А-ЯЁ][а-яё-]+\s+[А-ЯЁ][а-яё-]*(?:вич|вна|ична|ич)\b')),
    ('PERSON', re.compile(r'(?im)(?:ФИО|Ф\.И\.О\.|Автор|Ответственный|Исполнитель|Контактное лицо|Проверил|Согласовал)\s*[:=]\s*([^\n;]+)')),
    ('PASSPORT', re.compile(r'(?i)паспорт(?:\s+РФ)?\s*[:№]?\s*(\d{4}\s?\d{6})(?!\d)')),
    ('SNILS', re.compile(r'(?i)СНИЛС\s*[:№]?\s*(\d{11})(?!\d)')),
]


def field_kind(field,value):
    kind=FIELD_KIND.get(field.casefold())
    if not kind or isinstance(value,bool) or not isinstance(value,(str,int)) or TOKEN.fullmatch(str(value)):
        return None
    digits=re.sub(r'\D','',str(value))
    valid = ('@' in str(value) if kind=='EMAIL' else len(digits)==11 if kind=='SNILS'
             else len(digits)==10 if kind=='PASSPORT' else 7 <= len(digits) <= 15)
    return kind if valid else None


def _windows_key_blob(value, *, decrypt=False):
    """Protect the key for the current Windows user using DPAPI."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    source = (ctypes.c_ubyte * len(value)).from_buffer_copy(value)
    incoming, outgoing = Blob(len(value), source), Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    call = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    call.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                     ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    call.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    if not call(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing)):
        raise PrivacyError()
    try:
        return ctypes.string_at(outgoing.data, outgoing.size)
    finally:
        kernel32.LocalFree(outgoing.data)


def secret():
    configured = os.environ.get('PII_HMAC_SECRET')
    if configured is not None:
        if len(configured.encode()) < 32:
            raise PrivacyError()
        return configured.encode()
    root = Path(os.environ.get('SBORSHCHIK_WORKSPACE', Path(__file__).resolve().parents[1] / 'workspace'))
    windows = os.name == 'nt'
    path = root / 'private' / ('pii-hmac.key.dpapi' if windows else 'pii-hmac.key')
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not path.exists():
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, 'wb') as f:
                    key = secrets.token_bytes(32)
                    f.write(_windows_key_blob(key) if windows else key)
        if path.is_symlink() or (not windows and path.stat().st_mode & 0o077):
            raise PrivacyError()
        value = path.read_bytes()
        if windows:
            value = _windows_key_blob(value, decrypt=True)
        if len(value) < 32:
            raise PrivacyError()
        return value
    except PrivacyError:
        raise
    except Exception:
        raise PrivacyError() from None


class Guard:
    def __init__(self, key):
        self.key = key
        self.aliases = {}
        self.inverse = {}
        self.counts = {}
        self.lock = threading.RLock()

    def mark(self, kind, value):
        normalized = re.sub(r'\s+', ' ', value.strip()).casefold()
        if kind in ('PHONE', 'SNILS', 'PASSPORT'):
            normalized = re.sub(r'\D', '', value)
            if kind == 'PHONE' and len(normalized) == 11 and normalized.startswith('8'):
                normalized = '7' + normalized[1:]
        digest = hmac.new(self.key, (kind + ':' + normalized).encode(), hashlib.sha256).hexdigest()[:24]
        label = f'[PII_{kind}_{digest}]'
        with self.lock:
            self.aliases[value] = label
            self.inverse.setdefault(label, value)
        return label

    def spans(self, text):
        if not isinstance(text, str):
            raise PrivacyError()
        protected = [m.span() for m in TOKEN.finditer(text)]
        candidates = []
        for kind, pattern in PATTERNS:
            for m in pattern.finditer(text):
                a,b = m.span(1) if m.lastindex else m.span()
                if any(a < y and b > x for x,y in protected):
                    continue
                candidates.append((a,b,kind))
        with self.lock:
            known = list(self.aliases.items())
        for value, label in known:
            if not value:
                continue
            for m in re.finditer(re.escape(value),text):
                if not any(m.start() < y and m.end() > x for x,y in protected):
                    candidates.append((m.start(),m.end(),label.split('_')[1]))
        chosen=[]
        for a,b,kind in sorted(candidates,key=lambda x:(x[0],-(x[1]-x[0]))):
            if chosen and a < chosen[-1][1]:
                continue
            chosen.append((a,b,kind))
        return chosen

    def redact_with_spans(self,text):
        found=self.spans(text)
        out=[];pos=0;shift=0;mapping=[]
        for a,b,kind in found:
            token=self.mark(kind,text[a:b])
            out.extend([text[pos:a],token]);pos=b
            mapping.append((a,b,a+shift,a+shift+len(token)))
            shift += len(token)-(b-a)
        out.append(text[pos:])
        return ''.join(out),mapping

    def redact(self,text):
        try:
            safe,_=self.redact_with_spans(text)
            if self.spans(safe):
                raise PrivacyError()
            return safe
        except PrivacyError:
            raise
        except Exception:
            raise PrivacyError() from None

    def public(self,value,field=''):
        if field == 'filename' and isinstance(value,str):
            return self.redact(Path(value).stem) + Path(value).suffix
        kind = field_kind(field,value)
        if kind and value is not None and isinstance(value,(str,int)) and str(value).strip() and not TOKEN.fullmatch(str(value)):
            return self.mark(kind,str(value))
        if isinstance(value,str):
            if PERSON_FIELD.fullmatch(field) and value.strip() and value not in ('эксперт','авто') and not TOKEN.fullmatch(value):
                self.mark('PERSON',value)
            return self.redact(value)
        if isinstance(value,list):
            return [self.public(x) for x in value]
        if isinstance(value,tuple):
            return [self.public(x) for x in value]
        if isinstance(value,dict):
            # Register known name fields before processing unlabeled copies of the same value.
            for k,v in value.items():
                kind = field_kind(str(k),v)
                if kind and v is not None and isinstance(v,(str,int)) and str(v).strip() and not TOKEN.fullmatch(str(v)):
                    self.mark(kind,str(v))
                if isinstance(v,str) and PERSON_FIELD.fullmatch(str(k)) and v.strip() and v not in ('эксперт','авто') and not TOKEN.fullmatch(v):
                    self.mark('PERSON',v)
            return {self.redact(str(k)):self.public(v,str(k)) for k,v in value.items()
                    if k not in ('path','local_txt')}
        return value

    def restore(self,value):
        if isinstance(value,str):
            return TOKEN.sub(lambda m:self.inverse.get(m.group(),m.group()),value)
        if isinstance(value,list):return [self.restore(x) for x in value]
        if isinstance(value,dict):return {k:self.restore(v) for k,v in value.items()}
        return value

    def restore_response(self,data,original_user):
        restored=self.restore(data)
        # Provider offsets refer to pseudonymised text. Project them back to local source coordinates.
        if isinstance(data,dict) and isinstance(data.get('claims'),list) and '\nТекст:\n' in original_user:
            text=original_user.split('\nТекст:\n',1)[1]
            _,mapping=self.redact_with_spans(text)
            safe_text,_=self.redact_with_spans(text)
            for safe,row in zip(data['claims'],restored.get('claims',[])):
                if not isinstance(safe,dict) or not isinstance(row,dict):continue
                offset=safe.get('offset')
                quote=safe.get('quote')
                if isinstance(offset,int) and isinstance(quote,str) and safe_text[offset:offset+len(quote)] == quote:
                    start=to_original(offset,mapping)
                    end=to_original(offset+len(quote),mapping)
                    row['offset']=start
                    row['quote']=text[start:end]
                    qsafe,qmap=self.redact_with_spans(row['quote'])
                    vo=safe.get('value_offset')
                    vt=safe.get('value_text')
                    if not isinstance(vo,int) and isinstance(vt,str):
                        positions=[m.start() for m in re.finditer(re.escape(vt),qsafe)]
                        vo=positions[0] if len(positions)==1 else None
                    if isinstance(vo,int) and isinstance(vt,str) and qsafe[vo:vo+len(vt)]==vt:
                        vstart=to_original(vo,qmap);vend=to_original(vo+len(vt),qmap)
                        row['value_offset']=vstart
                        row['value_text']=row['quote'][vstart:vend]
                else:
                    row.pop('offset',None)
                    row.pop('value_offset',None)
        return restored


def to_original(offset,mapping):
    shift=0
    for a,b,x,y in mapping:
        if offset < x:break
        if x <= offset < y:return a
        shift=(b-a)-(y-x)+shift
    return offset+shift


def to_public(offset,mapping,end=False):
    shift=0
    for a,b,x,y in mapping:
        if offset < a:break
        if offset == a:return x
        if a < offset < b:return y if end else x
        shift=(y-x)-(b-a)+shift
    return offset+shift


_guards={}
_guard_lock=threading.RLock()


def guard():
    key=secret()  # check availability on EVERY boundary; no fail-open cached key
    ident=hashlib.sha256(key).digest()
    with _guard_lock:
        return _guards.setdefault(ident,Guard(key))


def public(value):
    return guard().public(value)


def inspect_documents(docs):
    try:
        g=guard()
        counts={}
        # Metadata may identify names which also occur in unlabeled source sentences.
        for d in docs:
            g.public(d.header)
            g.public(d.meta())
        for d in docs:
            for _,_,kind in g.spans(d.text):counts[kind]=counts.get(kind,0)+1
            g.redact(d.text)
        return {'checked':True,'counts':counts,'method':'HMAC-SHA256','local_originals':True,
                'note':'ФИО в известных полях; сомнительные случаи требуют ручной проверки. Регулярные выражения не гарантируют обнаружение всех ПД.'}
    except Exception:
        raise PrivacyError() from None


def register_stored_metadata(docs):
    """Re-register the metadata of the exact source snapshot being analyzed."""
    g = guard()
    metadata = {}
    for doc in docs:
        if "_file_metadata" not in doc and Path(doc.get("path") or doc["filename"]).suffix.lower() in (
                ".docx", ".pdf", ".xlsx"):
            # Old analyses never persisted the snapshot. Its source may have since been replaced.
            raise PrivacyError()
        fields = doc.get("_file_metadata", {})
        g.public(fields)
        metadata[doc["doc_id"]] = fields
    return metadata


def local_digest(value):
    return hmac.new(guard().key, json.dumps(value, ensure_ascii=False, sort_keys=True).encode(), hashlib.sha256).hexdigest()


def public_edits(original, applied):
    g=guard()
    safe,mapping=g.redact_with_spans(original)
    edits=[]
    for ed in applied:
        if ed.get('skipped'):continue
        edits.append({**ed, 'start':to_public(ed['start'],mapping),
                      'end':to_public(ed['end'],mapping,True), 'new':g.redact(ed['new'])})
    return safe,edits
