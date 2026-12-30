"""
Monitoring after service armada NIAGA, dari Google Sheets "Services 2027" (tab PAGI & SIANG).
Dijalankan otomatis oleh GitHub Actions (lihat .github/workflows/update-service.yml).

Alur:
  1. PAGI  : kunci unit yang sedang service hari itu.
  2. SIANG : cek nopol yang sama, sudah terutilize atau belum.
  3. H+1   : hasil final dari repo Productivity (trip per nopol + sheet Utilisasi PIC).
             Tab PAGI/SIANG cuma foto harian, jadi unit yang jalan sore baru kelihatan di sini.
  4. Baseline unit = data/asset_downtime.csv (NIAGA, bukan Stop Sewa), jadi armada store tidak terhitung.

Output (riwayat per tanggal tersimpan walau sheet ditimpa tiap hari):
  - data/service_units.csv   : unit service per tanggal + hasil siang
  - data/service_summary.csv : rekap per tanggal x site
"""

import csv
import json
import os
import re
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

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
PROD_BASE = os.environ.get('PROD_BASE', 'https://raw.githubusercontent.com/rahmatpambudi-dot/Productivity/main/')
H1_LOOKBACK = 10        # hari ke belakang yang masih disegarkan
H1_RULE = '2'           # naikkan kalau aturan hitung H+1 berubah, supaya hari sebelumnya dihitung ulang
# ============================================================

REQUIRED = ['Tanggal', 'Nopol', 'JenisArmada', 'StatusUtilization', 'descr', 'note', 'adddate', 'KategoriUpdate']
UNIT_COLS = ['Tanggal', 'Site', 'Nopol', 'Jenis Armada', 'Jenis Service', 'Target 12.00', 'Ada Pengganti',
             'Tgl Booking', 'Umur Booking (Hari)', 'Status Siang', 'Hasil', 'Hasil H+1', 'Trip H+1', 'Catatan']
SUM_COLS = ['Tanggal', 'Site', 'Baseline', 'Aset', 'Di Sheet', 'Utilize', 'Idle', 'Service',
            'Idle Belum Diupdate', 'Ada Data Siang', 'Available H+1', 'Utilize H+1', 'Update H+1', 'Aturan H+1']

UTIL, READY, STILL = 'Terutilize', 'Selesai, belum jalan', 'Masih service'
NOUPD, ABSENT, WAIT = 'Belum diupdate', 'Tidak ada di tab Siang', 'Menunggu data siang'

RUN, NORUN = 'Jalan', 'Tidak jalan'
NOTRIP, WAIT_H1 = 'Tidak ada data trip', 'Menunggu H+1'

# site di halaman Service -> (file trip, site di sheet Utilisasi PIC)
H1_SITES = {
    'NDC HCI Jababeka': ('JABABEKA', 'HCI JABABEKA'), 'NDC AHI Jababeka': ('JABABEKA', 'AHI JABABEKA'),
    'NDC KLS Jababeka': ('JABABEKA', 'KLS JABABEKA'), 'NDC FBI Jababeka': ('JABABEKA', 'FBI JABABEKA'),
    'NDC HCI Cikupa': ('CIKUPA', 'HCI CIKUPA'), 'NDC Sidoarjo': ('SDA', 'CORP SIDOARJO'),
    'RDC Tallo': ('TALLO', 'CORP TALLO'), 'RDC Tamora': ('TAMORA', 'CORP TAMORA'),
}
H1_SDC = {'SDC Barat': 'SDC_BARAT', 'SDC Timur': 'SDC_TIMUR'}
# KLS & FBI: angka sheet PIC dipakai apa adanya, tanpa tambahan transit Luar Kota
NO_LK_BUMP = {'NDC KLS Jababeka', 'NDC FBI Jababeka'}
# Lead time Luar Kota > 1 hari, disalin dari LEADTIME_MAP di ndc_rdc_template.html (repo Productivity)
LEADTIME = {'JABABEKA': {'Garut': 2,
              'Tasikmalaya': 2,
              'Tegal': 2,
              'Pekalongan': 2,
              'Semarang': 3,
              'Kudus': 3,
              'Yogyakarta': 3,
              'Solo': 3,
              'Purwokerto': 3,
              'Cilacap': 3,
              'Magelang': 3,
              'Kebumen': 3,
              'Surabaya': 3,
              'Gresik': 3,
              'Malang': 4,
              'Madiun': 4,
              'Kediri': 4,
              'Jember': 4,
              'Mojokerto': 4,
              'Bali': 5,
              'Lampung': 2,
              'Palembang': 4,
              'Jambi': 5,
              'Pekanbaru': 6,
              'Padang': 5,
              'Bengkulu': 5,
              'Medan': 9},
 'CIKUPA': {'Purwokerto': 2,
            'Semarang': 2,
            'Yogyakarta': 2,
            'Surabaya': 3,
            'Palembang': 4,
            'Jambi': 5,
            'Pekanbaru': 6,
            'Padang': 5,
            'Bengkulu': 5,
            'Medan': 9},
 'SDA': {'Jakarta': 3, 'Bali': 2, 'Banyuwangi': 2},
 'TALLO': {'Palu': 3, 'Palopo': 2, 'Mamuju': 2, 'Gorontalo': 3},
 'TAMORA': {'Pekanbaru': 2,
            'Banda Aceh': 2,
            'RANTAU PARAPAT': 2,
            'Bukittinggi': 4,
            'Padang': 4,
            'Jakarta': 10,
            'Jambi': 5,
            'Samosir': 2,
            'Sibolga': 2}}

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
            'Tanggal': tgl.isoformat(), 'Site': s, 'Baseline': bulan, 'Ada Data Siang': 'Tidak',
            'Available H+1': '', 'Utilize H+1': '', 'Update H+1': ''})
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
            'Status Siang': '', 'Hasil': WAIT, 'Hasil H+1': WAIT_H1, 'Trip H+1': '', 'Catatan': rec['note'] if INCLUDE_NOTES else ''})
    print(f'{tgl}: baseline {bulan} {len(base)} aset, {len(units)} service '
          f'({outside} unit service di luar baseline tidak dihitung)')
    return units, list(summ.values())


def fetch_prod(name):
    with urllib.request.urlopen(PROD_BASE + name, timeout=180) as r:
        return json.loads(r.read().decode('utf-8'))


def load_trips(key, since):
    """-> (tanggal trip terakhir, LC per (nopol, tgl), nopol transit Luar Kota per tgl)"""
    d = fetch_prod(f'data_{key}.json')
    maps, last = d['maps'], ''
    lc, transit = defaultdict(set), defaultdict(set)
    get = lambda r, c: maps[c][r[c]] if isinstance(r.get(c), int) and 0 <= r[c] < len(maps[c]) else ''
    for r in d['rows']:
        t = r.get('date') or ''
        last = max(last, t)
        if t < since:
            continue
        p = plate(get(r, 'nopol'))
        lc[p, t].add(r['lc'])
        if text(get(r, 'sa')).upper() == 'LUAR KOTA':
            for i in range(1, LEADTIME.get(key, {}).get(get(r, 'jalur'), 1)):
                transit[(date.fromisoformat(t) + timedelta(days=i)).isoformat()].add(p)
    return last, lc, transit


def apply_h1(units, summ, assets):
    """Isi hasil final per nopol dan utilisasi per site untuk tanggal yang sudah lewat."""
    today = datetime.now(timezone(timedelta(hours=7))).date()
    first = (today - timedelta(days=H1_LOOKBACK)).isoformat()
    days = [t for t in summ if first <= t < today.isoformat()]
    if not days:
        return
    util = fetch_prod('data_utilisasi.json')
    stamp = text(util['timestamp'])
    stamp_day = datetime.strptime(' '.join(stamp.split()[:3]), '%d %b %Y').date().isoformat()
    # Final hanya kalau Productivity ditarik SETELAH tanggal itu lewat (sheet PIC kadang diisi duluan)
    days = [t for t in days if t < stamp_day and any(
        r.get('Update H+1') != stamp or r.get('Aturan H+1') != H1_RULE for r in summ[t])]
    if not days:
        print(f'H+1: tidak ada yang baru dari Productivity {stamp}')
        return
    since = (date.fromisoformat(min(days)) - timedelta(days=10)).isoformat()
    trips = {k: load_trips(k, since) for k in sorted({f for f, _ in H1_SITES.values()})}
    sdc = {k: fetch_prod(f'data_{k}.json') for k in H1_SDC.values()}
    pic = {(r['site'], r['date']): r for r in util['rows']}

    for t in days:
        base = baseline(assets, date.fromisoformat(t))[1]
        state = {}                        # nopol SDC -> kode harian
        for d in sdc.values():
            i = (date.fromisoformat(t) - date.fromisoformat(d['date0'])).days
            for x in d['fleet']:
                code = x['d'][i] if 0 <= i < len(x['d']) else '.'
                if state.get(plate(x['n']), '.') == '.':
                    state[plate(x['n'])] = code

        for r in summ[t]:
            s, avail, used = r['Site'], '', ''
            if s in H1_SITES:
                f, name = H1_SITES[s]
                last, lc, transit = trips[f]
                p = pic.get((name, t), {})
                if last >= t and (p.get('arm_util') or 0) > 0 and (p.get('arm_avail') or 0) > 0:
                    avail, used = p['arm_avail'], p['arm_util']
                    if s not in NO_LK_BUMP:   # transit LK sesuai lead time tetap dihitung utilize
                        own = lambda q: f != 'JABABEKA' or base.get(q) == s
                        run = {q for q, d in lc if d == t and own(q)}
                        both = run | {q for q in transit.get(t, set()) if own(q)}
                        add = len(both) - max(used, len(run))
                        if add > 0:
                            used = max(used, min(avail, used + add))
                    avail, used = round(avail), round(used)
            elif s in H1_SDC:
                # Fleet Utilization SDC = UTL / AVB dari sheet Reporting Transport Barat & Timur (sama dgn Productivity).
                # Baris rep: [site, hari, aset, avb, utl, manpower, plan, aktual]. Final kalau semua site sudah terisi.
                d = sdc[H1_SDC[s]]
                i = (date.fromisoformat(t) - date.fromisoformat(d['date0'])).days
                rows = {x[0]: x for x in (d.get('rep') or {}).get('rows', []) if x[1] == i}
                if len(rows) == len(d['sites']) and sum(x[3] or 0 for x in rows.values()) > 0:
                    avail = sum(x[3] or 0 for x in rows.values())
                    used = min(avail, sum(x[4] or 0 for x in rows.values()))
                    avail, used = round(avail), round(used)
                else:
                    print(f'H+1 {t}: {s} baru {len(rows)} dari {len(d["sites"])} site di sheet Reporting, dikosongkan dulu')
            r['Available H+1'], r['Utilize H+1'], r['Update H+1'], r['Aturan H+1'] = avail, used, stamp, H1_RULE

        for r in units.get(t, []):
            p, s = plate(r['Nopol']), r['Site']
            # Paginya sudah tercatat service, jadi hanya LC di hari itu yang dihitung (bukan perkiraan transit)
            n = len(set().union(*(lc.get((p, t), set()) for _, lc, _ in trips.values())))
            if s in H1_SDC:
                c = state.get(p, '.')
                n = n or (int(c) if c.isdigit() else 0)
                res = RUN if n else NORUN if c in 'IN' else NOTRIP
            elif n:
                res = RUN
            elif s in H1_SITES:
                res = NORUN if trips[H1_SITES[s][0]][0] >= t else WAIT_H1
            else:
                res = NOTRIP
            r['Hasil H+1'], r['Trip H+1'] = res, n if res == RUN else ''
        print(f'H+1 {t}: {sum(r["Hasil H+1"] == RUN for r in units.get(t, []))} dari '
              f'{len(units.get(t, []))} unit service jalan (Productivity {stamp})')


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
        old_sum = {r['Site']: r for r in summ.get(t, [])}
        units[t], summ[t] = build_pagi(tgl, day, *baseline(assets, tgl))
        for r in units[t]:                # hasil H+1 yang sudah masuk jangan hilang
            o = old.get(plate(r['Nopol']), {})
            r['Hasil H+1'], r['Trip H+1'] = o.get('Hasil H+1') or WAIT_H1, o.get('Trip H+1') or ''
        for r in summ[t]:
            for c in ('Available H+1', 'Utilize H+1', 'Update H+1', 'Aturan H+1'):
                r[c] = old_sum.get(r['Site'], {}).get(c) or ''
        if any(plate(r['Nopol']) not in old for r in units[t]):   # unit service baru -> hitung ulang H+1
            for r in summ[t]:
                r['Update H+1'] = ''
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

    for r in (r for rows in units.values() for r in rows):
        r['Hasil H+1'] = r.get('Hasil H+1') or WAIT_H1
    try:
        apply_h1(units, summ, assets)
    except Exception as e:                # Productivity bermasalah -> data Pagi/Siang tetap tersimpan
        print(f'::warning::Update H+1 gagal: {type(e).__name__}: {e}')

    if not summ:
        print('Belum ada data.')
        return
    for path, cols, data in ((UNITS_PATH, UNIT_COLS, units), (SUMMARY_PATH, SUM_COLS, summ)):
        rows = [r for t in sorted(data) for r in sorted(data[t], key=lambda r: (r['Site'], r.get('Nopol', '')))]
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=cols, lineterminator='\n', restval='')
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
