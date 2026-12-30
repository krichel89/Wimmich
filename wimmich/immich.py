"""Immich-Client.

Gebaut gegen die offizielle OpenAPI-Spezifikation von Immich
(open-api/immich-openapi-specs.json im Projekt-Repository).

Bewusst serverunabhängig:

  * Nur die Standardauthentifizierung über den Kopfzeilen-Schlüssel
    ``x-api-key``. Das ist seit jeher unverändert.
  * Die Endpunktnamen wurden im Laufe der Zeit von Einzahl auf Mehrzahl
    umgestellt (``/asset/upload`` → ``/assets``, ``/album`` → ``/albums``).
    Welche Fassung ein Server spricht, wird EINMAL beim Verbinden
    ausprobiert und gemerkt - nicht an einer Versionsnummer festgemacht,
    denn die Zuordnung Version→Pfad ist nirgends verlässlich dokumentiert.
  * Felder, die neuere Server nicht mehr verlangen, ältere aber schon
    (``deviceAssetId``, ``deviceId``), werden mitgeschickt und beim
    ersten Ablehnen weggelassen.

Nichts davon setzt eine bestimmte Immich-Version voraus.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .plattform import https_kontext, netz_hinweis

USER_AGENT = "Wimmich"
TIMEOUT = 60
# Vorschauen duerfen NICHT in die grosse Zeitgrenze laufen: sie werden
# beim Blaettern geholt, und vier Wege a 60 s waeren vier Minuten, in
# denen das Fenster steht.
VORSCHAU_TIMEOUT = 8
# Vorabpruefung: nur die Frage „antwortet da ueberhaupt jemand?".
# Sie laeuft beim Start und vor jedem Serverzugriff und darf deshalb
# nicht lange dauern - nach vier Sekunden ist der Server fuer unsere
# Zwecke weg.
PING_TIMEOUT = 4

# Dateiendung -> Inhaltstyp, wie Immich es selbst fuehrt
# (server/src/utils/mime-types.ts). Der Server prueft den mitgeschickten
# Typ; "application/octet-stream" fuer alles fuehrt dazu, dass RAW-Dateien
# abgelehnt werden, obwohl die Endung unterstuetzt waere.
CONTENT_TYPES = {
    ".3fr": "image/3fr", ".ari": "image/ari", ".arw": "image/arw",
    ".cap": "image/cap", ".cin": "image/cin", ".cr2": "image/cr2",
    ".cr3": "image/cr3", ".crw": "image/crw", ".dcr": "image/dcr",
    ".dng": "image/dng", ".erf": "image/erf", ".fff": "image/fff",
    ".iiq": "image/iiq", ".k25": "image/k25", ".kdc": "image/kdc",
    ".mrw": "image/mrw", ".nef": "image/nef", ".nrw": "image/nrw",
    ".orf": "image/orf", ".ori": "image/ori", ".pef": "image/pef",
    ".psd": "image/psd", ".raf": "image/raf", ".raw": "image/raw",
    ".rw2": "image/rw2", ".rwl": "image/rwl", ".sr2": "image/sr2",
    ".srf": "image/srf", ".srw": "image/srw", ".x3f": "image/x3f",
    ".avif": "image/avif", ".bmp": "image/bmp", ".gif": "image/gif",
    ".jpeg": "image/jpeg", ".jpg": "image/jpeg", ".jpe": "image/jpeg",
    ".insp": "image/jpeg", ".mpo": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".heic": "image/heic", ".heif": "image/heif",
    ".hif": "image/hif", ".jp2": "image/jp2", ".jxl": "image/jxl",
    ".svg": "image/svg", ".tif": "image/tiff", ".tiff": "image/tiff",
    ".xmp": "application/xml",
}


def content_type_for(filename: str) -> str:
    """Inhaltstyp anhand der Endung; unbekanntes bleibt octet-stream."""
    endung = Path(filename).suffix.lower()
    return CONTENT_TYPES.get(endung, "application/octet-stream")

def _meckert_geraetefelder(payload: bytes | None) -> bool:
    """Bemaengelt der Server die Geraetefelder als UEBERFLUESSIG?"""
    text = (payload or b"").decode("utf-8", "replace").lower()
    return ("deviceassetid" in text or "deviceid" in text) and (
        "should not exist" in text or "unexpected" in text
        or "not allowed" in text
        or ("property" in text and "exist" in text))


def _verlangt_geraetefelder(payload: bytes | None) -> bool:
    """Verlangt der Server die Geraetefelder?"""
    text = (payload or b"").decode("utf-8", "replace").lower()
    return ("deviceassetid" in text or "deviceid" in text) and (
        "must be" in text or "should not be empty" in text
        or "required" in text)


def ist_dauerhafter_fehler(meldung: str) -> bool:
    """Fehler, die sich beim naechsten Lauf NICHT von selbst erledigen.

    Ein nicht unterstuetzter Dateityp bleibt es auch morgen noch. Solche
    Dateien immer wieder anzubieten haelt den Abgleich nur auf.
    """
    text = (meldung or "").lower()
    return "unsupported file type" in text or "nicht unterstützt" in text



def _kopfsicher(name: str) -> str:
    """Dateiname für den Kopf eines Formularteils.

    Ein Anführungszeichen oder ein Zeilenumbruch im Namen (auf dem Mac
    erlaubt) beendete die Angabe vorzeitig. Den echten Namen bekommt der
    Server im Feld „filename".
    """
    return name.translate({34: "'", 10: " ", 13: " "})


class _MultipartStrom:
    """Multipart-Rumpf, der die Dateien erst beim Absenden liest.

    urllib nimmt fuer `data` alles, was `read(n)` kann - dann muss aber
    die Laenge selbst mitgeschickt werden, sonst greift http.client zu
    „Transfer-Encoding: chunked", und darauf reagieren nicht alle
    Server freundlich. Deshalb rechnet __len__ die Gesamtlaenge vorher
    aus: Textteile plus Dateigroessen plus Trennzeilen.
    """

    BLOCK = 1024 * 256

    def __init__(self, boundary: str, felder: dict, dateien: list,
                 abgebrochen=None) -> None:
        self._abgebrochen = abgebrochen
        self._teile: list = []          # bytes ODER (Pfad, Groesse)
        for name, wert in felder.items():
            self._teile.append((
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{wert}\r\n").encode("utf-8"))
        for name, dateiname, pfad in dateien:
            self._teile.append((
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"; '
                f'filename="{_kopfsicher(dateiname)}"\r\n'
                f"Content-Type: {content_type_for(dateiname)}\r\n\r\n"
            ).encode("utf-8"))
            self._teile.append((str(pfad), Path(pfad).stat().st_size))
            self._teile.append(b"\r\n")
        self._teile.append(f"--{boundary}--\r\n".encode("utf-8"))

        self._laenge = sum(
            teil[1] if isinstance(teil, tuple) else len(teil)
            for teil in self._teile)
        self._i = 0
        self._offen = None
        self._uebrig = 0                # was von der offenen Datei noch fehlt
        self._rest = b""

    def __len__(self) -> int:
        return self._laenge

    def read(self, menge: int = -1) -> bytes:
        """Naechstes Stueck. menge<0 heisst: alles - das meiden wir."""
        if self._abgebrochen is not None and self._abgebrochen():
            raise ImmichError("abgebrochen")
        if menge is None or menge < 0:
            menge = self.BLOCK
        while len(self._rest) < menge and self._i < len(self._teile):
            teil = self._teile[self._i]
            if isinstance(teil, tuple):
                if self._offen is None:
                    self._offen = open(teil[0], "rb")   # noqa: SIM115
                    self._uebrig = teil[1]
                # Genau die angekündigte Menge: eine Datei, die während des
                # Hochladens wächst oder schrumpft, brächte sonst die
                # Längenangabe durcheinander, und der Server wartete.
                stueck = self._offen.read(min(self._uebrig, max(
                    menge - len(self._rest), self.BLOCK)))
                if stueck:
                    self._uebrig -= len(stueck)
                    self._rest += stueck
                    continue
                if self._uebrig:
                    self.close()
                    raise ImmichError("Datei hat sich während des Hochladens "
                                      "geändert")
                self._offen.close()
                self._offen = None
                self._i += 1
            else:
                self._rest += teil
                self._i += 1
        ergebnis, self._rest = self._rest[:menge], self._rest[menge:]
        return ergebnis

    def close(self) -> None:
        if self._offen is not None:
            self._offen.close()
            self._offen = None


class ImmichError(RuntimeError):
    """Fehler beim Reden mit dem Server."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class _UmleitungsWaechter(urllib.request.HTTPRedirectHandler):
    """Lässt den API-Schlüssel nicht auf einen fremden Rechner wandern.

    urllib nimmt bei 301/302/303/307 die ursprünglichen Kopfzeilen mit
    zum neuen Ziel - auch über Rechnergrenzen hinweg. GEMESSEN 0.3.42:
    ein untergeschobenes 302 genügte, damit ein fremder Server den
    Schlüssel im Klartext zu sehen bekam.

    Deshalb: eine Umleitung auf denselben Wirt UND dasselbe Verfahren
    geht durch (Immich hängt selbst gelegentlich einen Schrägstrich an),
    alles andere wird abgelehnt. Ein Abstieg von https auf http zählt
    ausdrücklich als „anderes Verfahren" - sonst läge der Schlüssel im
    Klartext auf der Leitung.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        alt = urllib.parse.urlsplit(req.full_url)
        neu = urllib.parse.urlsplit(urllib.parse.urljoin(req.full_url, newurl))
        if (neu.scheme, neu.netloc) != (alt.scheme, alt.netloc):
            raise ImmichError(
                f"Der Server hat auf {neu.scheme}://{neu.netloc} umgeleitet. "
                "Abgelehnt - der API-Schlüssel geht nicht an einen anderen "
                "Rechner. Bitte die Serveradresse in den Einstellungen "
                "richtigstellen.", code)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@dataclass
class ServerInfo:
    version: str = ""
    user: str = ""
    plural_paths: bool = True     # /assets statt /asset
    device_fields: bool = True    # deviceAssetId/deviceId mitschicken


@dataclass
class Album:
    id: str
    name: str
    asset_count: int = 0


@dataclass
class Freigabe:
    """Ein oeffentlicher Link auf ein Album oder einzelne Bilder."""

    id: str
    beschreibung: str = ""
    typ: str = "ALBUM"
    key: str = ""
    slug: str = ""
    album: str = ""
    laeuft_ab: str = ""
    mit_passwort: bool = False
    download: bool = True
    upload: bool = False
    anzahl: int = 0


@dataclass
class Nutzer:
    id: str
    name: str = ""
    mail: str = ""


@dataclass
class Person:
    id: str
    name: str
    hidden: bool = False


@dataclass
class SyncResult:
    checked: int = 0
    uploaded: int = 0
    already_there: int = 0
    failed: int = 0
    skipped: int = 0          # vom Server grundsätzlich abgelehnte Dateitypen
    errors: list[str] = field(default_factory=list)


def file_checksum(path: str | Path) -> str:
    """SHA-1 der Datei, Base64-kodiert.

    Genau das Format, das Immich für die Dublettenprüfung erwartet
    (Spezifikation: "Base64 or hex encoded SHA1 hash").
    """
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return base64.b64encode(digest.digest()).decode("ascii")


def normalise_base_url(url: str) -> str:
    """Macht aus allem, was Leute eintippen, eine brauchbare Basis.

    'fotos.example.de', 'https://fotos.example.de/', '.../api' und
    '.../api/' führen alle zum selben Ergebnis.
    """
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    # Alles ausser http/https ist keine Serveradresse. Ohne diese Sperre
    # landete "file:///…" oder "ftp://…" ungeprueft in urlopen.
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        return ""
    if not url.endswith("/api"):
        url += "/api"
    return url


class ImmichClient:
    """Schmaler Client. Kein SDK, keine Zusatzabhängigkeit."""

    def __init__(self, base_url: str = "", api_key: str = "") -> None:
        self.base_url = normalise_base_url(base_url)
        self.api_key = (api_key or "").strip()
        self.info = ServerInfo()
        # Wird beim Hochladen gefragt; True bricht mitten in der Datei ab
        self.abgebrochen = None
        # Fuer die Diagnose: warum die letzte Vorschau nicht kam und
        # welche Wege dabei probiert wurden.
        self.letzte_vorschauversuche: list[str] = []
        # Eigener Opener: nur so greift der Umleitungswaechter. Der
        # Standard-urlopen wuerde den Schluessel bei einer Umleitung
        # mitschicken.
        self._opener = urllib.request.build_opener(
            _UmleitungsWaechter(),
            urllib.request.HTTPSHandler(context=https_kontext()))

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    # -- Grundlagen ----------------------------------------------------

    def _request(self, method: str, path: str, *, query: dict | None = None,
                 body: dict | None = None, raw: object = None,   # bytes ODER ein Strom mit read()
                 content_type: str | None = None,
                 extra_headers: dict | None = None,
                 timeout: float | None = None) -> tuple[int, bytes]:
        if not self.configured:
            raise ImmichError("Server oder Schlüssel fehlt")

        url = self.base_url + path
        if query:
            clean = {k: v for k, v in query.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean, doseq=True)

        data = raw
        headers = {
            "x-api-key": self.api_key,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif content_type:
            headers["Content-Type"] = content_type
        if extra_headers:
            headers.update(extra_headers)

        request = urllib.request.Request(url, data=data, headers=headers,
                                         method=method)
        try:
            with self._opener.open(request,
                                   timeout=timeout or TIMEOUT) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()
        except urllib.error.URLError as exc:
            raise ImmichError(f"Server nicht erreichbar: {exc.reason}"
                              + netz_hinweis(exc.reason)) from exc
        except (OSError, http.client.HTTPException) as exc:
            # HTTPException ist KEIN OSError: eine mittendrin abgerissene
            # Antwort (IncompleteRead) beendete sonst den ganzen Abgleich.
            raise ImmichError(f"Verbindungsfehler: {exc}") from exc

    def _json(self, method: str, path: str, **kwargs):
        status, payload = self._request(method, path, **kwargs)
        if status == 401 or status == 403:
            raise ImmichError(
                "Schlüssel abgelehnt - die nötigen Rechte stehen in den "
                "Einstellungen unter Immich", status)
        if status >= 400:
            raise ImmichError(_error_text(status, payload), status)
        if not payload:
            return None
        try:
            return json.loads(payload)
        except ValueError:
            # Bis 0.4.7 kam hier None heraus, und das hieß überall „nichts
            # da": eine Wartungs- oder Anmeldeseite mit Status 200 räumte
            # so Alben, Personen und Serverbilder aus dem Index.
            raise ImmichError("Der Server antwortet mit etwas anderem als "
                              "Immich (Anmelde- oder Wartungsseite?)",
                              status) from None

    def _json_als(self, art: type, method: str, path: str, **kwargs):
        """Wie _json, verlangt aber eine Liste bzw. ein Wörterbuch."""
        data = self._json(method, path, **kwargs)
        if not isinstance(data, art):
            raise ImmichError("Unerwartete Antwort des Servers auf " + path)
        return data

    # -- Verbinden -----------------------------------------------------

    def erreichbar(self, timeout: float = PING_TIMEOUT) -> tuple[bool, str]:
        """Kurze Vorabpruefung: antwortet der Server?

        Getrennt von connect(), weil das Verbinden die volle Zeitgrenze
        von 60 s haben darf - diese Frage aber nicht. Sie wird gestellt,
        BEVOR irgendetwas Langes angefangen wird, damit das Fenster
        nicht steht.
        """
        if not self.configured:
            return False, "Immich ist nicht eingerichtet"
        try:
            self._request("GET", "/server/ping", timeout=timeout)
        except ImmichError as exc:
            if getattr(exc, "status", 0) == 404:
                return True, ""     # sehr alter Server, aber er antwortet
            return False, str(exc)
        return True, ""

    def connect(self, timeout: float | None = None) -> ServerInfo:
        """Erreichbarkeit prüfen und die Eigenheiten des Servers feststellen."""
        status, payload = self._request("GET", "/server/ping", timeout=timeout)
        if status == 404:
            # Sehr alte Server hatten /server-info/ping
            status, payload = self._request("GET", "/server-info/ping",
                                            timeout=timeout)
        if status >= 400:
            raise ImmichError(_error_text(status, payload), status)

        self.info = ServerInfo()

        for path in ("/server/version", "/server-info/version"):
            try:
                data = self._json("GET", path)
            except ImmichError:
                continue
            if isinstance(data, dict) and "major" in data:
                self.info.version = (
                    f"{data['major']}.{data['minor']}.{data['patch']}"
                )
                break

        try:
            me = self._json("GET", "/users/me")
        except ImmichError:
            me = None
        if isinstance(me, dict):
            self.info.user = me.get("email") or me.get("name") or ""

        # Mehrzahl oder Einzahl? Einmal ausprobieren statt raten.
        status, _ = self._request("GET", "/albums", query={"shared": "false"})
        self.info.plural_paths = status != 404

        return self.info

    def _path(self, plural: str, legacy: str) -> str:
        return plural if self.info.plural_paths else legacy

    # -- Vorhandensein prüfen ------------------------------------------

    def check_uploaded(self, items: list[tuple[str, str]]) -> dict[str, str | None]:
        """Prüft anhand der Prüfsumme, was schon auf dem Server liegt.

        items: Liste aus (eigene Kennung, Prüfsumme).
        Ergebnis: Kennung -> Asset-Kennung des Servers, oder None,
        wenn die Datei dort noch fehlt.
        """
        if not items:
            return {}
        payload = {"assets": [{"id": ident, "checksum": checksum}
                              for ident, checksum in items]}
        data = self._json_als(
            dict, "POST",
            self._path("/assets/bulk-upload-check", "/asset/bulk-upload-check"),
            body=payload,
        )
        result: dict[str, str | None] = {}
        for entry in data.get("results") or []:
            # 'reject' mit Grund 'duplicate' heißt: liegt schon da.
            if entry.get("action") == "reject" and entry.get("reason") == "duplicate":
                result[entry["id"]] = entry.get("assetId")
            else:
                result[entry["id"]] = None
        return result

    # -- Hochladen -----------------------------------------------------

    def upload(self, path: str, *, checksum: str | None = None,
               sidecar: str | None = None) -> tuple[str | None, bool]:
        """Datei hochladen.

        Ergebnis: (Asset-Kennung, war_schon_da). Ein XMP-Sidecar wird
        mitgeschickt, wenn er existiert - so kommen Bewertung und
        Farbmarkierung gleich mit auf den Server.
        """
        target = Path(path)
        stat = target.stat()
        created = _iso(stat.st_mtime)
        dateiname = unicodedata.normalize("NFC", target.name)

        fields = {
            "fileCreatedAt": created,
            "fileModifiedAt": created,
            "isFavorite": "false",
            "filename": dateiname,
        }
        if self.info.device_fields:
            # Ältere Server verlangen diese beiden Felder.
            fields["deviceAssetId"] = f"{dateiname}-{int(stat.st_mtime)}"
            fields["deviceId"] = "wimmich"

        # Nur die PFADE - gelesen wird erst beim Absenden, Stueck fuer
        # Stueck. Ein 100-MB-RAW liegt so nie im Speicher.
        files = [("assetData", dateiname, str(target))]
        if sidecar and Path(sidecar).exists():
            files.append(("sidecarData", Path(sidecar).name, str(sidecar)))

        headers = {"x-immich-checksum": checksum} if checksum else None
        status, payload = self._post_multipart(fields, files, headers)

        # Nur dann ohne Gerätefelder wiederholen, wenn der Server GENAU DIESE
        # Felder bemängelt. Vorher genügte irgendein 400er - eine Ablehnung
        # wegen eines nicht unterstützten Dateityps schaltete die Felder
        # dauerhaft ab, und danach scheiterte JEDER weitere Upload an
        # „deviceAssetId must be a string". Die meisten Immich-Fassungen
        # VERLANGEN die Felder.
        # ENTSCHIEDEN WIRD AN DER ANTWORT, nicht am Schalter. Der Schalter
        # sagt nur, wie der naechste Upload STARTET. Frueher stand er in
        # der Bedingung - bei gleichzeitigen Uploads (bis zu acht Faeden)
        # stellte der erste ihn um, und die uebrigen wiederholten deshalb
        # NICHT mehr. GEMESSEN 0.3.42 gegen einen Server, der die Felder
        # ablehnt: 3 von 8 Uploads scheiterten bei vier Straengen,
        # nacheinander keiner.
        if status == 400 and _meckert_geraetefelder(payload):
            self.info.device_fields = False
            fields.pop("deviceAssetId", None)
            fields.pop("deviceId", None)
            status, payload = self._post_multipart(fields, files, headers)
        elif status == 400 and _verlangt_geraetefelder(payload):
            # Umgekehrter Fall: der Server will sie doch haben.
            self.info.device_fields = True
            stat_neu = target.stat()
            fields["deviceAssetId"] = f"{target.name}-{int(stat_neu.st_mtime)}"
            fields["deviceId"] = "wimmich"
            status, payload = self._post_multipart(fields, files, headers)

        if status >= 400:
            raise ImmichError(_error_text(status, payload), status)

        try:
            data = json.loads(payload)
        except ValueError:
            data = None
        # Ohne Kennung ist nichts angekommen. Früher galt die Datei dann
        # trotzdem als erledigt und wurde nie wieder angeboten.
        if not isinstance(data, dict) or not data.get("id"):
            raise ImmichError("Upload ohne Bestätigung des Servers")
        return data["id"], bool(data.get("duplicate"))

    def _post_multipart(self, fields: dict, dateien: list, headers: dict | None):
        """Hochladen, ohne die Datei in den Speicher zu holen.

        `dateien` ist [(Feldname, Dateiname, Pfad), …]. Frueher stand
        hier ein bytearray, in das die ganze Aufnahme kopiert wurde -
        bei einem 100-MB-RAW belegte allein der Rumpf gut 200 MB
        (einmal das bytearray, einmal die bytes()-Kopie beim Absenden).
        Jetzt wird der Rumpf stueckweise von der Platte gelesen.
        """
        boundary = uuid.uuid4().hex
        strom = _MultipartStrom(boundary, fields, dateien, self.abgebrochen)
        try:
            return self._request(
                "POST", self._path("/assets", "/asset/upload"),
                raw=strom,
                content_type=f"multipart/form-data; boundary={boundary}",
                extra_headers={**(headers or {}),
                               "Content-Length": str(len(strom))},
            )
        finally:
            strom.close()      # sonst bleibt die Datei auf Windows gesperrt

    # -- Bilder, die (nur) auf dem Server liegen ------------------------

    def list_assets(self, seite: int = 1, groesse: int = 250) -> tuple[list[dict], bool]:
        """Eine Seite aller Server-Bilder. Ergebnis: (Eintraege, gibt_es_mehr).

        Laeuft ueber POST /search/metadata - denselben Weg, den Wimmich
        schon fuer die Bilder einer Person benutzt. Ein reines
        GET /assets gibt es in neueren Immich-Fassungen nicht mehr.
        """
        data = self._json_als(
            dict, "POST", "/search/metadata",
            body={"page": seite, "size": groesse, "withExif": True},
        )
        eintraege = data.get("assets")
        if not isinstance(eintraege, dict):
            raise ImmichError("Unerwartete Antwort des Servers auf die Bilderliste")
        elemente = eintraege.get("items") or []
        weiter = bool(eintraege.get("nextPage"))
        return elemente, weiter

    def thumbnail(self, asset_id: str, gross: bool = False) -> bytes | None:
        """Vorschaubild vom Server. Keine Ausnahme bei Misserfolg."""
        groesse = "preview" if gross else "thumbnail"
        # Mehrere Schreibweisen, weil sich der Weg zwischen den
        # Immich-Fassungen geaendert hat. Ein Fehlschlag darf NICHT die
        # restlichen Versuche verhindern - genau daran scheiterten
        # aeltere Server bisher stumm.
        versuche = [
            (f"/assets/{asset_id}/thumbnail", {"size": groesse}),
            (f"/assets/{asset_id}/thumbnail", None),
            (f"/asset/thumbnail/{asset_id}", {"format": "JPEG"}),
            (f"/asset/thumbnail/{asset_id}", None),
        ]
        if gross:
            versuche.insert(2, (f"/assets/{asset_id}/original", None))
        # Was jeder Weg geantwortet hat, steht in letzte_vorschauversuche -
        # das liest die Diagnose. Ein zusaetzlich gemerkter "letzter
        # Fehler" wurde nirgends gelesen und ist weg.
        self.letzte_vorschauversuche = []
        for pfad, abfrage in versuche:
            try:
                # Accept MUSS hier auf Bilddaten stehen. Der Vorgabewert
                # ist application/json - ein Server, der sich daran haelt,
                # lehnt einen Bildabruf damit ab.
                status, payload = self._request(
                    "GET", pfad, query=abfrage,
                    extra_headers={"Accept": "image/*, */*"},
                    timeout=VORSCHAU_TIMEOUT)
            except ImmichError as exc:
                self.letzte_vorschauversuche.append(f"{pfad}: {exc}")
                # Ist der Server gar nicht erreichbar, helfen die
                # anderen Schreibweisen auch nicht - sie kosten nur
                # dieselbe Wartezeit noch dreimal.
                if "nicht erreichbar" in str(exc) or "Verbindungsfehler" in str(exc):
                    break
                continue
            # Den ANTWORTTEXT mitschreiben, nicht nur Status und Groesse.
            # Bei 403 standen dort 117 Bytes, die das fehlende Recht
            # sofort benannt haetten - sie wurden bisher weggeworfen und
            # haben sechs Fassungen Fehlersuche gekostet.
            grund = ""
            if status >= 400:
                grund = _antworttext(payload)
            self.letzte_vorschauversuche.append(
                f"{pfad}: HTTP {status}, {len(payload or b'')} B"
                + (f" – {grund}" if grund else ""))
            if status < 400 and _sieht_nach_bild_aus(payload):
                return payload
            if status < 400 and payload:
                # 200 mit JSON oder einer Anmeldeseite: der Server hat
                # geantwortet, aber kein Bild geliefert. Das als Vorschau
                # weiterzureichen ergaebe eine kaputte Kachel.
                continue
        return None

    def delete_assets(self, asset_ids: list[str], endgueltig: bool = False) -> int:
        """Bilder auf dem Server loeschen.

        Vorgabe ist der PAPIERKORB von Immich (force=false): dort laesst
        sich das Bild zurueckholen, hier gibt es kein Rueckgaengig.
        Lehnt der Server das ab, wird NICHTS geloescht: ein HTTP 400
        kann auch eine falsche Kennung oder ein fehlendes Recht heissen.
        Endgueltig loescht nur, wer es mit endgueltig=True verlangt.

        Rueckgabe: Anzahl der uebergebenen Kennungen bei Erfolg.
        """
        if not asset_ids:
            return 0
        koerper = {"ids": list(asset_ids), "force": bool(endgueltig)}
        letzter: ImmichError | None = None
        for pfad in ("/assets", "/asset"):
            status, payload = self._request("DELETE", pfad, body=koerper)
            if status < 400:
                return len(asset_ids)
            letzter = ImmichError(_error_text(status, payload), status)
            if status != 404:
                break          # der Weg stimmt, der Server will nur nicht
        raise letzter or ImmichError("Löschen fehlgeschlagen")

    def download_original(self, asset_id: str) -> bytes | None:
        """Originaldatei vom Server holen - nur auf ausdruecklichen Wunsch."""
        for pfad in (f"/assets/{asset_id}/original", f"/asset/file/{asset_id}"):
            try:
                status, payload = self._request("GET", pfad)
            except ImmichError:
                return None
            if status < 400 and payload:
                return payload
        return None

    # -- Alben ---------------------------------------------------------


    def albums(self) -> list[Album]:
        data = self._json_als(list, "GET", self._path("/albums", "/album"))
        return [
            Album(id=a["id"], name=a.get("albumName", ""),
                  asset_count=int(a.get("assetCount") or 0))
            for a in data if a.get("id")
        ]

    def album_assets(self, album_id: str) -> list[dict]:
        """Alle Bilder eines Albums."""
        data = self._json_als(
            dict, "GET", self._path(f"/albums/{album_id}", f"/album/{album_id}")
        )
        return data.get("assets") or []

    def create_album(self, name: str, asset_ids: list[str] | None = None) -> str:
        data = self._json(
            "POST", self._path("/albums", "/album"),
            body={"albumName": name, "assetIds": asset_ids or []},
        ) or {}
        return data.get("id", "")

    def add_to_album(self, album_id: str, asset_ids: list[str]) -> int:
        """Bilder einem Album hinzufügen. Ergebnis: Anzahl der Neuzugänge."""
        if not asset_ids:
            return 0
        data = self._json(
            "PUT",
            self._path(f"/albums/{album_id}/assets", f"/album/{album_id}/assets"),
            body={"ids": asset_ids},
        ) or []
        return sum(1 for entry in data if entry.get("success"))

    def rename_album(self, album_id: str, name: str) -> bool:
        """Albumnamen auf dem Server ändern."""
        status, payload = self._request(
            "PATCH", self._path(f"/albums/{album_id}", f"/album/{album_id}"),
            body={"albumName": name})
        if status >= 400:
            raise ImmichError(_error_text(status, payload), status)
        return True

    def remove_from_album(self, album_id: str, asset_ids: list[str]) -> int:
        """Bilder aus einem Album nehmen - das Bild selbst bleibt bestehen."""
        if not asset_ids:
            return 0
        data = self._json(
            "DELETE",
            self._path(f"/albums/{album_id}/assets", f"/album/{album_id}/assets"),
            body={"ids": asset_ids},
        ) or []
        return sum(1 for entry in data if entry.get("success"))

    def delete_album(self, album_id: str) -> bool:
        """Album auf dem Server löschen. Die Bilder bleiben erhalten."""
        status, payload = self._request(
            "DELETE", self._path(f"/albums/{album_id}", f"/album/{album_id}"))
        if status >= 400:
            raise ImmichError(_error_text(status, payload), status)
        return True

    # -- Personen ------------------------------------------------------

    def people(self, with_hidden: bool = False) -> list[Person]:
        """Gesichter/Personen des Servers, seitenweise geholt."""
        result: list[Person] = []
        page = 1
        while True:
            data = self._json_als(
                dict, "GET", self._path("/people", "/person"),
                query={"page": page, "size": 500,
                       "withHidden": "true" if with_hidden else "false"},
            )
            batch = data.get("people") or []
            result.extend(
                Person(id=entry["id"],
                       name=entry.get("name") or "",
                       hidden=bool(entry.get("isHidden")))
                for entry in batch if entry.get("id"))
            if not data.get("hasNextPage") or not batch:
                break
            page += 1
            if page > 50:      # Notbremse gegen falsch gesetztes hasNextPage
                break
        return result

    # -- Teilen ---------------------------------------------------------

    def freigabe_url(self, eintrag: Freigabe) -> str:
        """Die oeffentliche Adresse eines Links zusammensetzen.

        Immich haengt den Schluessel an /share/ - mit eigener Wunsch-URL
        stattdessen an /s/ (belegt in der Immich-Doku und im Fehlerbericht
        27548). Die Basis ist die Serveradresse OHNE das /api am Ende:
        das ist die Weboberflaeche, nicht die Schnittstelle.
        """
        basis = self.base_url[:-4] if self.base_url.endswith("/api") else self.base_url
        if eintrag.slug:
            return f"{basis}/s/{eintrag.slug}"
        return f"{basis}/share/{eintrag.key}"

    @staticmethod
    def _freigabe_aus(eintrag: dict) -> Freigabe:
        album = eintrag.get("album") or {}
        return Freigabe(
            id=eintrag.get("id", ""),
            beschreibung=eintrag.get("description") or "",
            typ=eintrag.get("type") or "",
            key=eintrag.get("key") or "",
            slug=eintrag.get("slug") or "",
            album=album.get("albumName") or "",
            laeuft_ab=eintrag.get("expiresAt") or "",
            # Immich schickt das Passwort im Klartext mit; hier zaehlt
            # NUR, ob eines gesetzt ist - gespeichert wird es nirgends.
            mit_passwort=bool(eintrag.get("password")),
            download=bool(eintrag.get("allowDownload")),
            upload=bool(eintrag.get("allowUpload")),
            anzahl=len(eintrag.get("assets") or []),
        )

    def freigabe_erstellen(self, album_id: str = "", asset_ids: list[str] | None = None,
                           beschreibung: str = "", passwort: str = "",
                           laeuft_ab: str = "", download: bool = True,
                           upload: bool = False, metadaten: bool = True,
                           wunsch_url: str = "") -> Freigabe:
        """Oeffentlichen Link anlegen - POST /shared-links.

        Braucht `sharedLink.create`. Leere Felder werden WEGGELASSEN:
        ein mitgeschicktes leeres Passwort setzt sonst ein leeres
        Passwort, und expiresAt=null hiesse ausdruecklich „nie".
        """
        rumpf: dict = {"type": "ALBUM" if album_id else "INDIVIDUAL",
                       "allowDownload": bool(download),
                       "allowUpload": bool(upload),
                       "showMetadata": bool(metadaten)}
        if album_id:
            rumpf["albumId"] = album_id
        if asset_ids:
            rumpf["assetIds"] = list(asset_ids)
        if beschreibung:
            rumpf["description"] = beschreibung
        if passwort:
            rumpf["password"] = passwort
        if laeuft_ab:
            rumpf["expiresAt"] = laeuft_ab
        if wunsch_url:
            rumpf["slug"] = wunsch_url
        data = self._json("POST", "/shared-links", body=rumpf) or {}
        return self._freigabe_aus(data)

    def freigaben(self) -> list[Freigabe]:
        """Alle eigenen Links - GET /shared-links (sharedLink.read)."""
        data = self._json("GET", "/shared-links") or []
        return [self._freigabe_aus(e) for e in data if e.get("id")]

    def freigabe_loeschen(self, link_id: str) -> None:
        """Einen Link zuruecknehmen - DELETE /shared-links/{id}."""
        self._json("DELETE", f"/shared-links/{link_id}")

    def nutzer(self) -> list[Nutzer]:
        """Andere Konten auf diesem Server - GET /users (user.read)."""
        data = self._json("GET", "/users") or []
        return [Nutzer(id=e["id"], name=e.get("name") or "",
                       mail=e.get("email") or "")
                for e in data if e.get("id")]

    def album_freigeben(self, album_id: str, nutzer_ids: list[str],
                        rolle: str = "viewer") -> tuple[list[str], list[str]]:
        """Album an Konten desselben Servers - PUT /albums/{id}/users.

        Braucht `albumUser.create`. Rolle ist „viewer" (nur ansehen) oder
        „editor" (darf auch eigene Bilder hineinlegen).
        """
        if not nutzer_ids:
            return [], []
        rumpf = {"albumUsers": [{"userId": i, "role": rolle}
                                for i in nutzer_ids]}
        self._json("PUT", self._path(f"/albums/{album_id}/users",
                                     f"/album/{album_id}/users"), body=rumpf)
        # Immich antwortet mit dem ganzen Album, nicht je Nutzer - hier
        # zaehlt nur, dass der Aufruf durchging.
        return list(nutzer_ids), []

    def person_thumbnail(self, person_id: str) -> bytes | None:
        """Gesichtsbildchen einer Person - GET /people/{id}/thumbnail.

        Keine Ausnahme bei Misserfolg: fehlt das Bild (der Server hat es
        noch nicht gerechnet) oder kann der Server den Weg nicht, bleibt
        die Kachel eben leer. Accept MUSS auf Bilddaten stehen, sonst
        antwortet ein regeltreuer Server mit 406 - dieselbe Falle wie bei
        den Bildvorschauen.
        """
        status, payload = self._request(
            "GET", f"{self._path('/people', '/person')}/{person_id}/thumbnail",
            extra_headers={"Accept": "image/*, */*"},
            timeout=VORSCHAU_TIMEOUT)
        if status < 400 and _sieht_nach_bild_aus(payload):
            return payload
        return None

    def person_aendern(self, person_id: str, name: str | None = None,
                       versteckt: bool | None = None) -> Person:
        """Person umbenennen oder verstecken - PUT /people/{id}.

        Braucht am Schluessel das Recht `person.update`; ohne das
        antwortet der Server mit 403. Geschickt wird nur, was wirklich
        geaendert werden soll: ein mitgesendetes leeres Feld wuerde den
        vorhandenen Wert loeschen.
        """
        rumpf: dict = {}
        if name is not None:
            rumpf["name"] = name
        if versteckt is not None:
            rumpf["isHidden"] = bool(versteckt)
        if not rumpf:
            raise ImmichError("Nichts zu ändern")
        data = self._json(
            "PUT", f"{self._path('/people', '/person')}/{person_id}",
            body=rumpf) or {}
        return Person(id=data.get("id") or person_id,
                      name=data.get("name") or "",
                      hidden=bool(data.get("isHidden")))

    def personen_zusammenfuehren(self, ziel_id: str,
                                 quell_ids: list[str]) -> tuple[list[str], list[str]]:
        """Personen in eine zusammenfuehren - POST /people/{id}/merge.

        Braucht `person.merge`. Die Gesichter der Quellen haengen danach
        am Ziel, die Quellen sind weg. Immich antwortet je Quelle mit
        {id, success} - deshalb wird hier PRO EINTRAG ausgewertet und
        nicht am Gesamtstatus: ein Teilerfolg ist moeglich.
        """
        if not quell_ids:
            return [], []
        antwort = self._json(
            "POST", f"{self._path('/people', '/person')}/{ziel_id}/merge",
            body={"ids": list(quell_ids)}) or []
        gelungen = [e["id"] for e in antwort
                    if isinstance(e, dict) and e.get("success") and e.get("id")]
        gescheitert = [e["id"] for e in antwort
                       if isinstance(e, dict) and not e.get("success")
                       and e.get("id")]
        return gelungen, gescheitert

    def vorschlaege(self, typ: str, **einschraenkung) -> list[str]:
        """Werteliste zu einem Feld - fuer die Auswahl in der Oberflaeche.

        `typ` ist z. B. „city", „country", „state", „make", „model",
        „lensModel". Immich antwortet mit genau den Werten, die in der
        Sammlung wirklich vorkommen - deshalb wird hier gefragt, statt
        eine eigene Liste zu fuehren.
        """
        abfrage = {"type": typ}
        abfrage.update({k: v for k, v in einschraenkung.items() if v})
        daten = self._json("GET", "/search/suggestions", query=abfrage)
        if not isinstance(daten, list):
            return []
        return [str(w) for w in daten if w]

    def suche_metadaten(self, limit: int = 1000, **felder) -> list[dict]:
        """Metadatensuche mit beliebigen Feldern (city, make, model …).

        Leere Felder fliegen raus: ein mitgeschicktes `city: ""` wuerde
        auf Bilder OHNE Ort filtern statt auf alle.
        """
        rumpf = {k: v for k, v in felder.items() if v not in (None, "", [])}
        assets: list[dict] = []
        seite = 1
        while len(assets) < limit:
            daten = self._json(
                "POST", self._path("/search/metadata", "/search/metadata"),
                body={**rumpf, "page": seite, "size": 250},
            ) or {}
            block = (daten.get("assets") or {})
            posten = block.get("items") or []
            assets.extend(posten)
            if not block.get("nextPage") or not posten:
                break
            seite += 1
        return assets[:limit]

    def suche_klug(self, text: str, limit: int = 250) -> list[dict]:
        """Suche in normaler Sprache (CLIP) - braucht den ML-Dienst.

        Es gibt hier KEIN Blaettern ueber alle Seiten: die Antwort ist
        nach Passgenauigkeit sortiert, die erste Seite ist das, was
        zaehlt.
        """
        daten = self._json(
            "POST", "/search/smart",
            body={"query": text, "page": 1, "size": min(limit, 250)},
        ) or {}
        block = (daten.get("assets") or {})
        return (block.get("items") or [])[:limit]

    def assets_of_person(self, person_id: str, limit: int = 1000) -> list[dict]:
        """Bilder einer Person über die Metadatensuche."""
        assets: list[dict] = []
        page = 1
        while len(assets) < limit:
            data = self._json(
                "POST", self._path("/search/metadata", "/search/metadata"),
                body={"personIds": [person_id], "page": page, "size": 250},
            ) or {}
            block = (data.get("assets") or {})
            items = block.get("items") or []
            assets.extend(items)
            if not block.get("nextPage") or not items:
                break
            page += 1
        return assets[:limit]


def _iso(timestamp: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()


def _sieht_nach_bild_aus(payload: bytes | None) -> bool:
    """Sind das wirklich Bilddaten?

    Ein Server kann mit HTTP 200 antworten und trotzdem kein Bild
    schicken - JSON-Fehler, Anmeldeseite, Platzhalter eines Proxys. Das
    ungeprueft als Vorschau zu nehmen ergibt eine kaputte Kachel und
    verdeckt die eigentliche Ursache.
    """
    if not payload or len(payload) < 32:
        return False
    return (payload[:3] == b"\xff\xd8\xff"                    # JPEG
            or payload[:8] == b"\x89PNG\r\n\x1a\n"             # PNG
            or payload[:6] in (b"GIF87a", b"GIF89a")
            or payload[:2] in (b"II", b"MM")                   # TIFF
            or (payload[:4] == b"RIFF" and payload[8:12] == b"WEBP"))


def _antworttext(payload: bytes | None) -> str:
    """Klartext aus einer Fehlerantwort - ohne die Statuszeile davor."""
    if not payload:
        return ""
    try:
        data = json.loads(payload)
        if isinstance(data, dict):
            wert = data.get("message") or data.get("error") or ""
            if isinstance(wert, list):
                wert = "; ".join(str(w) for w in wert)
            return str(wert)[:200]
    except (ValueError, TypeError):
        pass
    return payload[:200].decode("utf-8", errors="replace").strip()


def _error_text(status: int, payload: bytes) -> str:
    text = ""
    try:
        data = json.loads(payload)
        if isinstance(data, dict):
            text = str(data.get("message") or data.get("error") or "")
    except (ValueError, TypeError):
        text = payload[:200].decode("utf-8", errors="replace") if payload else ""
    return f"HTTP {status}" + (f": {text}" if text else "")
