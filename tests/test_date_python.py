"""lib/date contra datetime y zoneinfo de Python.

    python3 tests/test_date_python.py

Compila y corre tests/date_python.scar y compara:
- 400 días al azar del año 1 al 9999: la fecha, el día de la semana, el día
  del año y la vuelta (date.fromordinal);
- 300 instantes al azar (unos 2000 años a cada lado de 1970): los campos en
  UTC, la vuelta, ISO 8601 y formato (strftime, con los nombres en español);
- Chile continental, Isla de Pascua, Magallanes, un desfase fijo y UTC en 300
  instantes al azar entre 2019 y 2040 y cada 3,5 horas durante los 16 días
  alrededor de cada cambio de hora de esos años (con zoneinfo:
  America/Santiago, Pacific/Easter, America/Punta_Arenas): la fecha local, el
  desfase, ISO con desfase y la vuelta a UTC;
- fechas locales alrededor de cada cambio, incluidas las que no existen y las
  que pasan dos veces, a UTC (zoneinfo con fold=0);
- 200 textos ISO 8601 de seis formas y 9 mal escritos;
- sumar meses (el día se queda en el último del mes si no existe).

Sin la base de zonas del sistema (zoneinfo), se omite la parte de zonas.
"""

import os
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def utc_of(s):
    return EPOCH + timedelta(seconds=s)


def main():
    try:
        from zoneinfo import ZoneInfo
        zones = [ZoneInfo("America/Santiago"), ZoneInfo("Pacific/Easter"), ZoneInfo("America/Punta_Arenas"),
                 timezone(timedelta(minutes=330)), timezone.utc]
    except Exception:
        zones = None

    with tempfile.TemporaryDirectory() as tmp:
        binary = os.path.join(tmp, "f")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/date_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_date_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary], cwd=ROOT_DIR, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            print(r.stdout + r.stderr)
            print("test_date_python: FALLA, el programa terminó con", r.returncode)
            return 1

    bad_list, n = [], 0
    count_ = {}

    def equal(etq, a, b):
        nonlocal n
        n += 1
        if a != b:
            bad_list.append(f"{etq}: SCAR {a!r}, Python {b!r}")

    for line_ in r.stdout.splitlines():
        p = line_.split(" ")
        etq = p[0]
        count_[etq] = count_.get(etq, 0) + 1
        if etq == "DAY":
            d = int(p[1])
            esp = date.fromordinal(d + 719163)
            equal(f"DAY {d}", tuple(int(x) for x in p[2:5]), (esp.year, esp.month, esp.day))
            equal(f"DAY {d} semana", int(p[8]), (esp.weekday() + 1) % 7)
            equal(f"DAY {d} del año", int(p[9]), esp.timetuple().tm_yday)
            equal(f"DAY {d} vuelta", int(p[10]), d)
        elif etq == "SECS":
            s = int(p[1])
            esp = utc_of(s)
            equal(f"SECS {s}", tuple(int(x) for x in p[2:8]),
                  (esp.year, esp.month, esp.day, esp.hour, esp.minute, esp.second))
            equal(f"SECS {s} vuelta", int(p[8]), s)
            equal(f"SECS {s} iso", p[9], f"{esp.year:04d}-{esp.month:02d}-{esp.day:02d}T{esp:%H:%M:%S}Z")
        elif etq == "FMT":
            s = int(p[1])
            esp = utc_of(s)
            day_, month_ = DAYS[esp.weekday()], MONTHS[esp.month - 1]
            want = (f"{day_}|{day_[:3]}|{esp.day:02d}|{month_}|{month_[:3]}|{esp.year:04d}|{esp.month:02d}|"
                      f"{esp:%H:%M:%S}|{esp.timetuple().tm_yday:03d}|%")
            equal(f"FMT {s}", " ".join(p[2:]), want)
        elif etq == "LOC" and zones is not None:
            s, z = int(p[1]), int(p[2])
            esp = utc_of(s).astimezone(zones[z])
            equal(f"LOC {s} zona {z}", tuple(int(x) for x in p[3:9]),
                  (esp.year, esp.month, esp.day, esp.hour, esp.minute, esp.second))
            offset_ = int(esp.utcoffset().total_seconds() // 60)
            equal(f"LOC {s} zona {z} desfase", int(p[9]), offset_)
            sign = "-" if offset_ < 0 else "+"
            equal(f"LOC {s} zona {z} iso", p[10],
                  f"{esp:%Y-%m-%dT%H:%M:%S}{sign}{abs(offset_) // 60:02d}:{abs(offset_) % 60:02d}")
            # la vuelta a UTC con fold=0: en la hora que pasa dos veces, la primera
            forward_ = datetime(esp.year, esp.month, esp.day, esp.hour, esp.minute, esp.second, tzinfo=zones[z], fold=0)
            equal(f"LOC {s} zona {z} vuelta", int(p[11]), int(forward_.timestamp()))
        elif etq == "INST" and zones is not None:
            a, m, d, h, mi, se = (int(x) for x in p[1:7])
            for k, zone in enumerate(zones[:2]):
                esp = int(datetime(a, m, d, h, mi, se, tzinfo=zone, fold=0).timestamp())
                equal(f"INST {a}-{m}-{d} {h}:{mi} zona {k}", int(p[7 + k]), esp)
        elif etq == "ISO":
            shape, off = int(p[1]), int(p[2])
            a, m, d, h, mi, se = (int(x) for x in p[3:9])
            if shape == 0:
                h = mi = se = 0
                off = 0
            elif shape == 1:
                se = 0
                off = 0
            elif shape == 2:
                off = 0
            elif shape == 5:
                off = (abs(off) // 60) * 60 * (-1 if off < 0 else 1)
            esp = int((datetime(a, m, d, h, mi, se, tzinfo=timezone.utc) - timedelta(minutes=off)).timestamp())
            equal(f"ISO {' '.join(p[10:])}", p[9], str(esp))
            text_ = " ".join(p[10:])
            if sys.version_info >= (3, 11):
                equal(f"ISO {text_} fromisoformat", int(p[9]),
                      int(datetime.fromisoformat(text_).replace(tzinfo=datetime.fromisoformat(text_).tzinfo
                                                                or timezone.utc).timestamp()))
        elif etq == "ISOMAL":
            equal(f"ISOMAL {p[1]}", p[2], "true")
        elif etq == "MONTH":
            a, m, d = (int(x) for x in p[1:4])
            k = int(p[7])
            total = a * 12 + (m - 1) + k
            na, nm = total // 12, total % 12 + 1
            last = (date(na + (nm == 12), nm % 12 + 1, 1) - timedelta(days=1)).day
            equal(f"MONTH {a}-{m}-{d} + {k}", tuple(int(x) for x in p[8:11]), (na, nm, min(d, last)))

    missing = [e for e in ("DAY", "SECS", "FMT", "LOC", "INST", "ISO", "ISOMAL", "MONTH") if count_.get(e, 0) == 0]
    if bad_list or missing:
        for m in bad_list[:15]:
            print("  ", m)
        print(f"test_date_python: FALLA, {len(bad_list)} diferencias en {n} comparaciones (faltan: {missing})")
        return 1
    extra = "" if zones is not None else " (sin zoneinfo: sin la parte de zonas)"
    print(f"OK: fecha igual a datetime/zoneinfo en {n} comparaciones (calendario del año 1 al 9999, UTC, "
          f"Chile, Pascua y Magallanes de 2019 a 2040 con cada cambio de hora, ISO 8601, formato, meses){extra}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
