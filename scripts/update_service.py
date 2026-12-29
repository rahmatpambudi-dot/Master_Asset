"""
Monitoring after service armada NIAGA, dari Google Sheets "Services 2027" (tab PAGI & SIANG).
Dijalankan otomatis oleh GitHub Actions (lihat .github/workflows/update-service.yml).

Alur:
  1. PAGI  : kunci unit yang sedang service hari itu.
  2. SIANG : cek nopol yang sama, sudah terutilize atau belum.
  3. Baseline unit = data/asset_downtime.csv (NIAGA, bukan Stop Sewa), jadi armada store tidak terhitung.

Output (riwayat per tanggal tersimpan walau sheet ditimpa tiap hari):
  - data/service_units.csv   : unit service per tanggal + hasil siang
  - data/service_summary.csv : rekap per tanggal x site
"""

import csv
import json
import os
import re
from datetime import datetime, timedelta

# ============================================================
# CONFIG
# ============================================================
SPREADSHEET_ID = '1YZbHnXLf_q9xkwJ9tETHfeeP6pehzIuQBIt7VIT4wvE'
ASSET_PATH = 'data/asset_downtime.csv'
UNITS_PATH = 'data/service_units.csv'
SUMMARY_PATH = 'data/service_summary.csv'
KLASIFIKASI = {'NIAGA'}
EXCLUDE_SITES = {'SDC FBI'}
TARGET_JENIS = {'service rutin', 'service vendor luar'}   # kena target selesai jam 12.00
INCLUDE_NOTES = False   # True = kolom note ikut ke CSV. Ingat: repo ini PUBLIC.
# ============================================================

REQUIRED = ['Tanggal', 'Nopol', 'JenisArmada', 'StatusUtilization', 'descr', 'note', 'adddate', 'KategoriUpdate']
UNIT_COLS = ['Tanggal', 'Site', 'Nopol', 'Jenis Armada', 'Jenis Service', 'Target 12.00', 'Ada Pengganti',
             'Tgl Booking', 'Umur Booking (Hari)', 'Status Siang', 'Hasil', 'Catatan']
SUM_COLS = ['Tanggal', 'Site', 'Baseline', 'Aset', 'Di Sheet', 'Utilize', 'Idle', 'Service',
            'Idle Belum Diupdate', 'Ada Data Siang']

UTIL, READY, STILL = 'Terutilize', 'Selesai, belum jalan', 'Masih service'
NOUPD, ABSENT, WAIT = 'Belum diupdate', 'Tidak ada di tab Siang', 'Menunggu data siang'

SDC_TIMUR = ('ABEPURA', 'JAYAPURA', 'AMBON', 'MALUKU', 'KENDARI', 'KUPANG', 'LOMBOK', 'MANADO',
             'PALU', 'SORONG', 'TERNATE', 'MAKASSAR', 'GORONTALO')
SDC_BARAT = ('BANJARMASIN', 'BANJAR MASIN', 'BATAM', 'PANGKAL', 'PONTIANAK', 'SAMARINDA', 'TARAKAN',
             'BALIKPAPAN', 'PADANG', 'PALEMBANG', 'PEKANBARU', 'JAMBI', 'ACEH', 'BENGKULU', 'LAMPUNG', 'MEDAN')
MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']


def text(v):
    return re.sub(r'\s+', ' ', str(v if v is not None else '')).strip()


def plate(v):
    return re.sub(r'[^A-Z0-9]', '', text(v).upper())


def to_date(v):
    """Serial number Google Sheets, ISO, atau dd/mm/yyyy -> date"""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return (datetime(1899, 12, 30) + timedelta(days=v)).date()
    for pat, fmt in ((r'\d{4}-\d{2}-\d{2}', '%Y-%m-%d'), (r'\d{1,2}/\d{1,2}/\d{4}', '%d/%m/%Y')):
        m = re.match(pat, text(v))
        if m:
            try:
                return datetime.strptime(m.group(0), fmt).date()
            except ValueError:
                return None
    return None


def site_group(r):
    kat, site, bu = (text(r[c]).upper() for c in ('Kategori Site', 'Site Name', 'BU Site'))
    if kat == 'HUB':
        return f'HUB {bu or "LAINNYA"}'
    if kat == 'SDC':
        if bu == 'FBI':
            return 'SDC FBI'
        if any(k in site for k in SDC_TIMUR):
            return 'SDC Timur'
        if any(k in site for k in SDC_BARAT):
            return 'SDC Barat'
        return 'SDC Lainnya'
    if kat == 'NDC':
        if 'JABABEKA' in site:
            return f'NDC {next((b for b in ("AHI", "HCI", "FBI", "KLS") if b in site), bu)} Jababeka'
        if 'CIKUPA' in site:
            return 'NDC HCI Cikupa'
        if 'SIDOARJO' in site:
            return 'NDC Sidoarjo'
    if kat == 'RDC':
        if 'TAMORA' in site:
            return 'RDC Tamora'
        if any(k in site for k in ('TALLO', 'MAKASAR', 'MAKASSAR')):
            return 'RDC Tallo'
    return f'{kat} {site}'.strip()


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline='', encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def month_key(b):
    m = re.match(r'([A-Z][a-z]{2})-(\d{2})$', text(b))
    return (2000 + int(m.group(2)), MONTHS.index(m.group(1)) + 1) if m and m.group(1) in MONTHS else None


def baseline(assets, tgl):
    """Aset bulan yang sama dengan tanggal; kalau belum ada, bulan terakhir sebelumnya."""
    months = {month_key(r['Bulan']): r['Bulan'] for r in assets if month_key(r['Bulan'])}
    ok = [k for k in months if k <= (tgl.year, tgl.month)]
    if not ok:
        raise ValueError(f'Tidak ada baseline aset untuk {tgl}')
    bulan = months[max(ok)]
    base = {}
    for r in assets:
        if r['Bulan'] != bulan or text(r['State']).lower() == 'stop sewa' \
                or text(r['Klasifikasi Kendaraan']).upper() not in KLASIFIKASI:
            continue
        s = site_group(r)
        if s not in EXCLUDE_SITES:
            base.setdefault(plate(r['NOPOL']), s)
    return bulan, base


def is_service(rec):
    return bool(re.match(r'(service|servis|asuransi)', rec['descr'], re.I))


def parse_tab(values, name):
    """-> {date: {plate: record}}. Nopol dobel (misal RIT 2): yang Utilize diprioritaskan."""
    if not values or not any(text(h) for h in values[0]):
        print(f'[{name}] tab kosong')
        return {}
    header = [text(h) for h in values[0]]
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise ValueError(f'Tab {name}: kolom hilang/berubah nama: {missing}')
    idx = {c: header.index(c) for c in REQUIRED}
    out, bad = {}, 0
    for row in values[1:]:
        g = lambda c: row[idx[c]] if idx[c] < len(row) else ''
        p = plate(g('Nopol'))
        if not p:
            continue
        tgl = to_date(g('Tanggal'))
        if not tgl:
            bad += 1
            continue
        rec = {'nopol': text(g('Nopol')).upper(), 'armada': text(g('JenisArmada')),
               'status': text(g('StatusUtilization')), 'descr': text(g('descr')), 'note': text(g('note')),
               'book': to_date(g('adddate')), 'noupd': text(g('KategoriUpdate')).lower() == 'belum diupdate'}
        day = out.setdefault(tgl, {})
        if p not in day or (rec['status'] == 'Utilize' and day[p]['status'] != 'Utilize'):
            day[p] = rec
    if bad:
        print(f'Peringatan [{name}]: {bad} baris dilewati karena Tanggal tidak terbaca')
    print(f'[{name}] ' + (', '.join(f'{t}: {len(v)} unit' for t, v in out.items()) or 'tidak ada baris data'))
    return out


def outcome(rec):
    if rec is None:
        return ABSENT
    if is_service(rec):
        return STILL
    if rec['status'] == 'Utilize':
        return UTIL
    return NOUPD if rec['noupd'] else READY


def build_pagi(tgl, day, bulan, base):
    units, summ = [], {}
    for s in base.values():
        r = summ.setdefault(s, dict.fromkeys(SUM_COLS, 0) | {
            'Tanggal': tgl.isoformat(), 'Site': s, 'Baseline': bulan, 'Ada Data Siang': 'Tidak'})
        r['Aset'] += 1
    outside = 0
    for p, rec in day.items():
        svc = is_service(rec)
        if p not in base:
            outside += svc
            continue
        r = summ[base[p]]
        r['Di Sheet'] += 1
        if not svc:
            r['Utilize' if rec['status'] == 'Utilize' else 'Idle'] += 1
            r['Idle Belum Diupdate'] += rec['status'] != 'Utilize' and rec['noupd']
            continue
        r['Service'] += 1
        units.append({
            'Tanggal': tgl.isoformat(), 'Site': base[p], 'Nopol': rec['nopol'], 'Jenis Armada': rec['armada'],
            'Jenis Service': rec['descr'],
            'Target 12.00': 'Ya' if rec['descr'].lower() in TARGET_JENIS else 'Tidak',
            'Ada Pengganti': 'Ya' if rec['status'] == 'Available' else 'Tidak',
            'Tgl Booking': rec['book'].isoformat() if rec['book'] else '',
            'Umur Booking (Hari)': max((tgl - rec['book']).days, 0) if rec['book'] else '',
            'Status Siang': '', 'Hasil': WAIT, 'Catatan': rec['note'] if INCLUDE_NOTES else ''})
    print(f'{tgl}: baseline {bulan} {len(base)} aset, {len(units)} service '
          f'({outside} unit service di luar baseline tidak dihitung)')
    return units, list(summ.values())


def save(tab_values):
    pagi, siang = parse_tab(tab_values.get('PAGI'), 'PAGI'), parse_tab(tab_values.get('SIANG'), 'SIANG')
    assets = read_csv(ASSET_PATH)
    units = {}
    summ = {}
    for r in read_csv(UNITS_PATH):
        units.setdefault(r['Tanggal'], []).append(r)
    for r in read_csv(SUMMARY_PATH):
        summ.setdefault(r['Tanggal'], []).append(r)

    for tgl, day in pagi.items():
        t = tgl.isoformat()
        old = {plate(r['Nopol']): r for r in units.get(t, [])}
        had = any(r['Ada Data Siang'] == 'Ya' for r in summ.get(t, []))
        units[t], summ[t] = build_pagi(tgl, day, *baseline(assets, tgl))
        if had and tgl not in siang:      # tab SIANG sudah dikosongkan: pertahankan hasil lama
            for r in units[t]:
                o = old.get(plate(r['Nopol']))
                r['Status Siang'], r['Hasil'] = (o['Status Siang'], o['Hasil']) if o else ('', ABSENT)
            for r in summ[t]:
                r['Ada Data Siang'] = 'Ya'

    for tgl, day in siang.items():
        t = tgl.isoformat()
        if t not in summ:
            print(f'Peringatan: SIANG {t} tidak punya data PAGI, dilewati')
            continue
        for r in units.get(t, []):
            rec = day.get(plate(r['Nopol']))
            r['Status Siang'] = rec['descr'] if rec else ''
            r['Hasil'] = outcome(rec)
        for r in summ[t]:
            r['Ada Data Siang'] = 'Ya'

    if not pagi and not siang:
        print('Tidak ada data baru. CSV lama dipertahankan.')
        return
    for path, cols, data in ((UNITS_PATH, UNIT_COLS, units), (SUMMARY_PATH, SUM_COLS, summ)):
        rows = [r for t in sorted(data) for r in sorted(data[t], key=lambda r: (r['Site'], r.get('Nopol', '')))]
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=cols, lineterminator='\n')
            w.writeheader()
            w.writerows(rows)
        print(f'OK -> {path} ({len(rows)} baris)')


def main():
    import gspread
    from google.oauth2.service_account import Credentials
    creds = Credentials.from_service_account_info(
        json.loads(os.environ['GOOGLE_CREDENTIALS']),
        scopes=['https://www.googleapis.com/auth/spreadsheets.readonly'])
    ss = gspread.authorize(creds).open_by_key(SPREADSHEET_ID)
    tabs = {text(ws.title).upper(): ws for ws in ss.worksheets()}
    if 'PAGI' not in tabs:
        raise ValueError(f'Tab PAGI tidak ditemukan. Tab yang ada: {list(tabs)}')
    save({t: tabs[t].get_all_values(value_render_option='UNFORMATTED_VALUE')
          for t in ('PAGI', 'SIANG') if t in tabs})


if __name__ == '__main__':
    main()
