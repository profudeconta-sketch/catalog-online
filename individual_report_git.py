"""Tranzacții atomice exclusiv în repository-ul privat al catalogului."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from document_storage import PRIVATE_REPO, DOCUMENT_ROOT, DocumentStorageError, DocumentConflictError
from diriginte_report_storage import SOURCE_PATHS

_SHA = re.compile(r"[0-9a-f]{40}")
_WRITE_PATH = re.compile(r"documente_scolare/(?:registru_documente\.json|registru_notificari\.json|2026-2027/[0-9a-f]{24}/[0-9a-f]{32}\.pdf|rapoarte_diriginte/2026-2027/(?:interval_0[1-5](?:_publicare_individuala)?|interval_02_revizia_04|interval_02_publicare_individuala_revizia_03)\.json)")
_READ_ARCHIVE = re.compile(r"documente_scolare/rapoarte_diriginte/2026-2027/interval_02_revizia_0[234]\.json|documente_scolare/rapoarte_diriginte/2026-2027/interval_02_publicare_individuala_revizia_03\.json")


def _sha(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode()+data).hexdigest()


def _valid_sha(value):
    return isinstance(value,str) and _SHA.fullmatch(value) is not None


class PrivateReportGit:
    """Scrie numai documente/registre aprobate; ref non-force = CAS."""
    def __init__(self, token):
        if not isinstance(token,str) or not token.strip():
            raise DocumentStorageError("Accesul privat nu este configurat.")
        self.token=token.strip()

    def request(self, method, suffix, body=None, *, optional=False):
        url=f"https://api.github.com/repos/{PRIVATE_REPO}/{suffix}"
        req=urllib.request.Request(url,method=method,
             headers={"Authorization":f"Bearer {self.token}","Accept":"application/vnd.github+json",
                      "Content-Type":"application/json","User-Agent":"CatalogOnlineRaportIndividual",
                      "Cache-Control":"no-cache"},
             data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req,timeout=25) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as ex:
            if optional and ex.code==404:return None
            if ex.code in (409,422):raise DocumentConflictError("Revizia privată s-a schimbat; operația a fost oprită.") from ex
            raise DocumentStorageError(f"Operația privată a eșuat (HTTP {ex.code}).") from ex
        except Exception as ex:
            raise DocumentStorageError("Operația privată nu a putut fi confirmată.") from ex

    def head(self):
        value=self.request("GET","git/ref/heads/main").get("object",{}).get("sha")
        if not _valid_sha(value):raise DocumentStorageError("Revizia privată nu a fost confirmată.")
        return value

    def read(self, path, revision, *, optional=False):
        if (path not in SOURCE_PATHS and not _WRITE_PATH.fullmatch(path) and not _READ_ARCHIVE.fullmatch(path)) or not _valid_sha(revision):
            raise DocumentStorageError("Sursa solicitată nu este permisă.")
        payload=self.request("GET",f"contents/{urllib.parse.quote(path,safe='/')}?ref={revision}",optional=optional)
        if payload is None:return None,None
        try:
            raw=base64.b64decode("".join(payload["content"].split()),validate=True)
            if payload["size"]!=len(raw) or _sha(raw)!=payload["sha"]:raise ValueError()
        except Exception as ex:raise DocumentStorageError("Integritatea sursei private nu poate fi confirmată.") from ex
        return raw,payload["sha"]

    def tree(self, commit):
        tree=self.request("GET",f"git/commits/{commit}").get("tree",{}).get("sha")
        if not _valid_sha(tree):raise DocumentStorageError("Arborele privat nu a fost confirmat.")
        return tree

    def tree_map(self, tree):
        data=self.request("GET",f"git/trees/{tree}?recursive=1")
        if data.get("truncated") or not isinstance(data.get("tree"),list):
            raise DocumentStorageError("Arborele privat este incomplet.")
        return {x["path"]:x["sha"] for x in data["tree"] if x.get("type")=="blob"}

    def publish(self, expected, files, *, new_paths, message):
        if not _valid_sha(expected) or not files or not set(new_paths)<=set(files):
            raise DocumentStorageError("Tranzacție privată invalidă.")
        if any(not _WRITE_PATH.fullmatch(p) or not isinstance(raw,bytes) or not raw for p,raw in files.items()):
            raise DocumentStorageError("Destinație privată nepermisă.")
        if self.head()!=expected:raise DocumentConflictError("Revizia privată s-a schimbat.")
        base=self.tree(expected); before=self.tree_map(base)
        if any(p in before for p in new_paths):
            raise DocumentConflictError("Un document imuabil există deja.")
        def blob(item):
            path, raw=item
            result=self.request("POST","git/blobs",{"encoding":"base64","content":base64.b64encode(raw).decode()})
            if result.get("sha")!=_sha(raw):raise DocumentStorageError("Blobul privat nu a fost confirmat.")
            return {"path":path,"mode":"100644","type":"blob","sha":result["sha"]}
        # Găzduirea este privată, iar niciun nume sau conținut nu este logat.
        with ThreadPoolExecutor(max_workers=3) as pool:
            entries=list(pool.map(blob,files.items()))
        tree=self.request("POST","git/trees",{"base_tree":base,"tree":entries}).get("sha")
        if not _valid_sha(tree):raise DocumentStorageError("Arborele tranzacției nu a fost confirmat.")
        after=self.tree_map(tree)
        changed={p for p in before.keys()|after.keys() if before.get(p)!=after.get(p)}
        expected_changed={p for p,raw in files.items() if before.get(p)!=_sha(raw)}
        if changed!=expected_changed or any(after.get(p)!=_sha(raw) for p,raw in files.items()):
            raise DocumentStorageError("Tranzacția ar modifica alte date; operația a fost oprită.")
        commit=self.request("POST","git/commits",{"message":message,"tree":tree,"parents":[expected]}).get("sha")
        if not _valid_sha(commit):raise DocumentStorageError("Commit-ul privat nu a fost confirmat.")
        if self.head()!=expected:raise DocumentConflictError("Datele s-au schimbat înaintea publicării.")
        result=self.request("PATCH","git/refs/heads/main",{"sha":commit,"force":False})
        if result.get("object",{}).get("sha")!=commit:raise DocumentStorageError("Publicarea nu a fost confirmată.")
        # Verifică commit-ul exact; dacă un părinte deschide între timp, noua
        # scriere este un succesor, nu dovada eșecului publicării inițiale.
        if self.tree(commit)!=tree:raise DocumentStorageError("Commit-ul publicat nu corespunde tranzacției.")
        return commit
