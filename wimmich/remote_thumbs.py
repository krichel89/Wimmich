"""Vorschauen für Bilder, die nur auf dem Server liegen.

Grundregel des Projekts bleibt gewahrt: das ORIGINAL wird nie von selbst
geholt. Hier landen ausschließlich die kleinen Vorschaubilder, die die
Kachel braucht - und die auch nur, wenn sie tatsächlich angezeigt wird.

Der Cache liegt neben dem Kachel-Cache der lokalen Bilder und darf
jederzeit gelöscht werden; er wird bei Bedarf neu gefüllt.

Copyright (C) 2026 Harald Krichel. Freie Software unter der GNU GPL v3
oder später; siehe LICENSE. Ohne jede Gewährleistung.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from .config import CACHE_DIR, ERSTER_SERVER, Config

REMOTE_DIR = CACHE_DIR / "remote"

_sperre = threading.Lock()
_client_sperre = threading.Lock()
_ersatz_clients: dict[str, object] = {}
_letzte_meldung = ""
# Ist ein Server nicht erreichbar, wird bis zu diesem Zeitpunkt gar
# nicht mehr bei IHM gefragt. Ohne diese Sperre wartet JEDE Kachel und
# jede Lupe erneut die volle Zeitgrenze ab - das Fenster steht dann.
# Je Server ein eigener Zeitpunkt: ein hängender Server B darf die
# Vorschauen von Server A nicht mit ausbremsen.
_tot_bis: dict[str, float] = {}
TOTPAUSE = 30.0
_umzug_geprueft = False


def _tot(server: str) -> bool:
    return time.monotonic() < _tot_bis.get(server, 0.0)


def _stirbt(server: str) -> None:
    _tot_bis[server] = time.monotonic() + TOTPAUSE


def server_gilt_als_tot(server: str = "") -> bool:
    """Wird ein Server gerade uebersprungen? - fuer Meldung und Diagnose.

    Ohne Angabe: gilt IRGENDEIN Server als tot.
    """
    if server:
        return _tot(server)
    return any(time.monotonic() < wann for wann in _tot_bis.values())


def _serverordner(server: str) -> Path:
    """Je Server ein eigener Unterordner im Cache.

    Muss sein: dieselbe Immich-Kennung auf zwei Servern wäre sonst
    dieselbe Datei, und Server B bekäme die Vorschau von Server A.
    """
    sauber = "".join(z for z in (server or ERSTER_SERVER)
                     if z.isalnum() or z in "-_") or "unbekannt"
    return REMOTE_DIR / sauber


def _altbestand_umziehen() -> int:
    """Einmalig: der flache Cache von früher wandert nach ERSTER_SERVER.

    Vor Schema 12 lagen alle Vorschauen direkt in REMOTE_DIR, weil es
    nur einen Server gab. Sie werden verschoben statt weggeworfen -
    das ist ein Umbenennen im selben Dateisystem und spart das erneute
    Holen von zigtausend Kacheln.
    """
    global _umzug_geprueft
    if _umzug_geprueft:
        return 0
    _umzug_geprueft = True
    if not REMOTE_DIR.exists():
        return 0
    ziel = _serverordner(ERSTER_SERVER)
    anzahl = 0
    for datei in sorted(REMOTE_DIR.glob("*.jpg")):
        try:
            ziel.mkdir(parents=True, exist_ok=True)
            datei.replace(ziel / datei.name)
            anzahl += 1
        except OSError:
            break        # kein Grund, es weiter zu versuchen
    return anzahl


def letzte_meldung() -> str:
    """Warum die letzte Vorschau nicht kam - fuer die Diagnose."""
    return _letzte_meldung


def ersatz_client(server: str):
    """Selbst gebauter Client dieses Servers, falls es einen gibt."""
    return _ersatz_clients.get(server)


def clients_vergessen() -> None:
    """Nach geänderten Einstellungen: der alte Schlüssel gilt nicht mehr."""
    with _client_sperre:
        _ersatz_clients.clear()
    _tot_bis.clear()


def _client_bei_bedarf(server: str):
    """Eigener Client, falls das Fenster keinen mitgibt.

    Frueher hing alles an einem Client, der EINMAL beim Start gebaut
    wurde. War der Server da gerade nicht erreichbar, blieben alle
    Serverkacheln fuer den Rest der Sitzung leer. Jetzt wird bei Bedarf
    einer aufgebaut und behalten - je Server einer.
    """
    global _letzte_meldung
    with _client_sperre:
        vorhanden = _ersatz_clients.get(server)
        if vorhanden is not None:
            return vorhanden
        from .immich import ImmichClient, ImmichError
        konto = Config().server(server)
        if konto is None or not konto.eingerichtet:
            _letzte_meldung = "Dieser Server ist nicht eingerichtet"
            return None
        client = ImmichClient(konto.url, konto.key)
        try:
            client.connect()
        except ImmichError as exc:
            _letzte_meldung = f"Verbindung fehlgeschlagen: {exc}"
            return None
        _ersatz_clients[server] = client
        return client


def cache_path(immich_id: str, gross: bool = False, server: str = "") -> Path:
    """Ablageort einer Vorschau - im Ordner des jeweiligen Servers."""
    sauber = "".join(z for z in immich_id if z.isalnum() or z in "-_")
    endung = "_p.jpg" if gross else "_t.jpg"
    return _serverordner(server) / (sauber + endung)


def cached(immich_id: str, gross: bool = False, server: str = "") -> bytes | None:
    """Vorschau aus dem Cache, ohne den Server zu fragen."""
    _altbestand_umziehen()
    pfad = cache_path(immich_id, gross, server)
    try:
        return pfad.read_bytes() if pfad.exists() else None
    except OSError:
        return None


def fetch(client, immich_id: str, gross: bool = False,
          server: str = "") -> bytes | None:
    """Vorschau liefern - aus dem Cache, sonst einmal vom Server holen.

    Liefert None, wenn der Server sie nicht hergibt. Das ist kein Fehler:
    die Kachel zeigt dann einen Platzhalter.
    """
    global _letzte_meldung
    server = server or ERSTER_SERVER
    vorhanden = cached(immich_id, gross, server)
    if vorhanden:
        return vorhanden

    if _tot(server):
        return None          # Server gilt gerade als nicht erreichbar

    if client is None:
        client = _client_bei_bedarf(server)
    if client is None:
        return None

    try:
        daten = client.thumbnail(immich_id, gross=gross)
    except Exception as exc:                     # Netz, Zeitgrenze, alles
        _letzte_meldung = f"{immich_id}: {exc}"
        _stirbt(server)
        return None
    if not daten:
        _letzte_meldung = f"{immich_id}: Server lieferte keine Vorschau"
        if getattr(client, "letzte_vorschauversuche", None) and any(
                "nicht erreichbar" in v or "Verbindungsfehler" in v
                for v in client.letzte_vorschauversuche):
            _stirbt(server)
        return None
    _tot_bis[server] = 0.0

    with _sperre:
        try:
            ziel = cache_path(immich_id, gross, server)
            ziel.parent.mkdir(parents=True, exist_ok=True)
            vorlaeufig = ziel.with_suffix(".part")
            vorlaeufig.write_bytes(daten)
            vorlaeufig.replace(ziel)
        except OSError:
            pass          # Ohne Cache geht es auch, nur langsamer
    return daten


# -- Gesichter -----------------------------------------------------------

def person_cache_path(person_id: str, server: str = "") -> Path:
    """Ablageort eines Gesichtsbildchens - eigene Endung, gleicher Ort."""
    sauber = "".join(z for z in person_id if z.isalnum() or z in "-_")
    return _serverordner(server) / (sauber + "_g.jpg")


def fetch_person(client, person_id: str, server: str = "") -> bytes | None:
    """Gesichtsbildchen liefern - aus dem Cache, sonst einmal vom Server.

    Teilt sich mit den Bildvorschauen die Pause fuer einen toten Server:
    haengt Immich, sollen nicht auch noch fuenfzig Gesichter in die
    Zeitgrenze laufen.
    """
    global _letzte_meldung
    server = server or ERSTER_SERVER
    _altbestand_umziehen()
    pfad = person_cache_path(person_id, server)
    try:
        if pfad.exists():
            return pfad.read_bytes()
    except OSError:
        pass

    if _tot(server):
        return None
    if client is None:
        client = _client_bei_bedarf(server)
    if client is None:
        return None

    try:
        daten = client.person_thumbnail(person_id)
    except Exception as exc:
        _letzte_meldung = f"Gesicht {person_id}: {exc}"
        _stirbt(server)
        return None
    if not daten:
        return None
    _tot_bis[server] = 0.0
    with _sperre:
        try:
            pfad.parent.mkdir(parents=True, exist_ok=True)
            vorlaeufig = pfad.with_suffix(".part")
            vorlaeufig.write_bytes(daten)
            vorlaeufig.replace(pfad)
        except OSError:
            pass
    return daten


def clear() -> int:
    """Cache leeren. Ergebnis: Anzahl gelöschter Dateien."""
    if not REMOTE_DIR.exists():
        return 0
    anzahl = 0
    for datei in REMOTE_DIR.glob("**/*.jpg"):
        try:
            datei.unlink()
            anzahl += 1
        except OSError:
            pass
    return anzahl
