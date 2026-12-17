#!/usr/bin/env python3
"""
Østfold-nyheter – en reklamefri nyhetsoversikt.

Henter RSS fra lokale kilder, slår dem sammen, sorterer etter tid og lager
en ren HTML-side (nyheter.html) som åpnes i nettleseren.

Kun standardbiblioteket – ingen pip install nødvendig.
Kjør:   python3 ostfold_nyheter.py
Valg:   --ikke-aapne   (bare lag filen, ikke åpne nettleser)
        --timer 48     (vis saker fra siste 48 timer, standard 72)
"""
import argparse, html, json, re, sys, webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

# ---------------------------------------------------------------------------
# KILDER – legg til / fjern fritt. betalt=True gir en liten "kan være låst"-merking.
# ---------------------------------------------------------------------------
def gnews(q):
    return f"https://news.google.com/rss/search?q={quote(q)}&hl=no&gl=NO&ceid=NO:no"

KILDER = [
    {"navn": "NRK ØSTFOLD",          "url": "https://www.nrk.no/ostfold/siste.rss",        "betalt": False},  
    {"navn": "NRK VEST"     ,        "url": "https://www.nrk.no/vestland.rss",             "betalt": False},
    {"navn": "NRK Trønderlag"     ,  "url": "https://www.nrk.no/trondelag/siste.rss",      "betalt": False},
    {"navn": "BBC UK"     ,          "url": "https://feeds.bbci.co.uk/news/uk/rss.xml",    "betalt": False},  
    {"navn": "Sveriges RADIO"     ,  "url": "http://api.sr.se/api/rss/group/27511",        "betalt": False},
    {"navn": "Danmarks RADIO"     ,  "url": "https://www.dr.dk/nyheder/service/feeds/senestenyt",       "betalt": False},  
    {"navn": "Flightradar24",        "url": "https://www.flightradar24.com/blog/feed/",                 "betalt": False, "by": "Fly", "timer": 336},
    {"navn": "Aviation News "     ,  "url": "https://aero-news.net/news/rssfeed.xml",                   "betalt": False},
    {"navn": "OpenAI News "       ,  "url": "https://openai.com/news/rss.xml",                          "betalt": False}, 
    {"navn": "SPACE_X "           ,  "url": "cosmiclog.com/tag/spacex/feed",                            "betalt": False},
]

# TIPS: Kilder som skriver sjelden (blogger o.l.) kan få lengre tidsgrense enn
# standard 72 timer ved å legge til f.eks. "timer": 336  (= 14 dager), slik:
# {"navn": "Flightradar24", "url": "https://www.flightradar24.com/blog/feed/", "betalt": False, "by": "Fly", "timer": 336},

# Hvilken by hører avisene til? (brukes til by-filteret)
AVIS_BY = {
    "Fredriksstad Blad": "Fredrikstad", "Sarpsborg Arbeiderblad": "Sarpsborg",
    "Moss Avis": "Moss", "Halden Arbeiderblad": "Halden",
}
# Aviser med betalingsmur – også når sakene kommer inn via Google Nyheter
BETALT_NAVN = ("fredriksstad blad", "f-b.no", "sarpsborg arbeiderblad", "sa.no", "moss avis",
               "moss-avis", "halden arbeiderblad", "ha-halden", "smaalenenes avis", "smaalenene",
               "dagbladet pluss", "aftenposten", "dagens næringsliv", "dn.no")
BYER = ["Fredrikstad", "Sarpsborg", "Moss", "Halden"]


def finn_by(kilde, tittel, ingress, navn):
    if kilde.get("by"):
        return kilde["by"]
    if navn in AVIS_BY:
        return AVIS_BY[navn]
    tekst_ = f"{tittel} {ingress}".lower()
    for by in BYER:
        if by.lower() in tekst_:
            return by
    return "Østfold ellers"

# Sett til True hvis du vil ha by-knappene (Alle / Fredrikstad / ...) øverst på siden
VIS_BYKNAPPER = False

UA = "Mozilla/5.0 (Ostfold-nyheter personlig RSS-leser)"
UT = Path(__file__).with_name("nyheter.html")


def hent(kilde):
    try:
        with urlopen(Request(kilde["url"], headers={"User-Agent": UA}), timeout=15) as r:
            return kilde, r.read(), None
    except Exception as e:
        return kilde, None, str(e)


def tekst(el, *navn):
    for n in navn:
        for barn in el:
            tag = barn.tag.split("}")[-1]
            if tag == n:
                if n == "link" and barn.get("href"):
                    return barn.get("href")
                if barn.text and barn.text.strip():
                    return barn.text.strip()
    return ""


def dato(s):
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except Exception:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def rens(s, maks=260):
    s = re.sub(r"<[^>]+>", " ", html.unescape(s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= maks else s[:maks].rsplit(" ", 1)[0] + " …"


def tolk(kilde, data):
    rot = ET.fromstring(data)
    saker = []
    for el in rot.iter():
        if el.tag.split("}")[-1] not in ("item", "entry"):
            continue
        tittel = rens(tekst(el, "title"), 300)
        lenke = tekst(el, "link", "guid")
        if not tittel or not lenke.startswith("http"):
            continue
        navn, betalt = kilde["navn"], kilde["betalt"]
        # Google Nyheter: "Tittel - Avisnavn" -> bruk avisnavnet som kilde
        if navn == "Google Nyheter" and " - " in tittel:
            tittel, kildenavn = tittel.rsplit(" - ", 1)
            betalt = any(b in kildenavn.lower() for b in BETALT_NAVN)
            navn = f"{kildenavn} (via Google)"
        ingress = "" if kilde["navn"] == "Google Nyheter" else rens(tekst(el, "description", "summary"))
        saker.append({
            "tittel": tittel,
            "lenke": lenke,
            "ingress": ingress,
            "tid": dato(tekst(el, "pubDate", "published", "updated", "date")),
            "kilde": navn,
            "betalt": betalt,
            "by": finn_by(kilde, tittel, ingress, kilde["navn"]),
        })
    return saker


def nokkel(t):
    return re.sub(r"[^a-zæøå0-9]", "", t.lower())[:60]


DAGER = ["mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag"]
MND = ["januar", "februar", "mars", "april", "mai", "juni", "juli", "august",
       "september", "oktober", "november", "desember"]
BY_VALG = ["Alle", "Fredrikstad", "Sarpsborg", "Moss", "Halden", "Østfold ellers"]
e = lambda s: html.escape(str(s), quote=True)


def bygg_side(saker, feil, timer):
    """Skriver nyhetene rett inn i HTML – siden virker uten JavaScript.
    JavaScript brukes bare til filtrene (by, kilde, søk, bare gratis)."""
    liste, dag = [], None
    for s in saker:
        lok = s["tid"].astimezone() if s["tid"] else None
        dg = f"{DAGER[lok.weekday()].capitalize()} {lok.day}. {MND[lok.month-1]}" if lok else "Uten dato"
        if dg != dag:
            dag = dg
            liste.append(f'<h2 class="dag">{e(dg)}</h2>')
        liste.append(
            f'<article data-by="{e(s["by"])}" data-k="{e(s["kilde"])}" data-b="{1 if s["betalt"] else 0}">'
            f'<div class="linje"><span class="kilde">{e(s["kilde"])}</span>'
            + (f'<span>{lok:%H:%M}</span>' if lok else '')
            + ('<span class="las">kan være låst</span>' if s["betalt"] else '')
            + f'</div><a href="{e(s["lenke"])}" target="_blank" rel="noopener">{e(s["tittel"])}</a>'
            + (f'<p>{e(s["ingress"])}</p>' if s["ingress"] else '')
            + '</article>')
    if not saker:
        liste.append('<div class="tom">Fant ingen saker. Sjekk nettforbindelsen og kjør skriptet på nytt.</div>')

    byer = "".join(
        f'<button class="by" data-by="{e(b)}" aria-pressed="{"true" if b == "Alle" else "false"}">{e(b)}'
        f'<small>{len(saker) if b == "Alle" else sum(s["by"] == b for s in saker)}</small></button>'
        for b in BY_VALG + sorted({k["by"] for k in KILDER if k.get("by") and k["by"] not in BY_VALG}))
    if not VIS_BYKNAPPER:
        byer = ""
    kilder = "".join(f'<button class="chip" data-k="{e(k)}" aria-pressed="true">{e(k)}</button>'
                     for k in sorted({s["kilde"] for s in saker}))
    feil_html = ""
    if feil:
        feil_html = (f"<details class='feil'><summary>{len(feil)} kilde(r) svarte ikke</summary><ul>"
                     + "".join(f"<li>{e(k)} – {e(f)}</li>" for k, f in feil) + "</ul></details>")
    return (MAL.replace("__LISTE__", "\n".join(liste))
               .replace("__BYER__", byer).replace("__BYSKJUL__", "" if VIS_BYKNAPPER else " hidden").replace("__KILDER__", kilder)
               .replace("__ANTALL__", str(len(saker)))
               .replace("__OPPDATERT__", datetime.now().strftime("%d.%m.%Y kl. %H:%M"))
               .replace("__TIMER__", str(timer)).replace("__FEIL__", feil_html))


MAL = r"""<!DOCTYPE html>
<html lang="no"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Østfold-nyheter</title>
<meta name="theme-color" content="#0b6e4f">
<meta name="mobile-web-app-capable" content="yes">
<style>
:root{color-scheme:light dark;--bg:#f6f5f1;--kort:#fff;--ink:#16181b;--dim:#5d6168;--linje:#e3e1da;--aksent:#0b6e4f}
@media (prefers-color-scheme:dark){:root{--bg:#141517;--kort:#1d1f22;--ink:#e9e7e2;--dim:#9a9ea5;--linje:#2b2e33;--aksent:#3fb68b}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
header{background:var(--bg);border-bottom:1px solid var(--linje);padding:14px max(4vw,14px)}
@media (min-width:700px){header{position:sticky;top:0;z-index:2}}
h1{margin:0 0 2px;font-size:26px}.meta{color:var(--dim);font-size:13px}
.verktoy{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}
input[type=search]{flex:1 1 220px;font:inherit;padding:9px 12px;border:1px solid var(--linje);border-radius:8px;background:var(--kort);color:var(--ink)}
.byer,.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
.by{font:inherit;font-size:15px;font-weight:600;padding:7px 14px;border-radius:8px;border:1px solid var(--linje);background:var(--kort);color:var(--ink);cursor:pointer}
.by[aria-pressed=true]{background:var(--aksent);border-color:var(--aksent);color:#fff}
.by small{font-weight:400;opacity:.75;margin-left:4px}
.chip{font:inherit;font-size:13px;padding:5px 11px;border-radius:99px;border:1px solid var(--linje);background:var(--kort);color:var(--ink);cursor:pointer}
.chip[aria-pressed=false]{opacity:.4}
.js-only{display:none}.js .js-only{display:flex}
label.gratis{align-items:center;gap:6px;font-size:14px;color:var(--dim)}
main{max-width:860px;margin:0 auto;padding:8px max(4vw,14px) 60px}
.dag{margin:24px 0 8px;font-size:13px;font-weight:600;color:var(--dim)}
article{background:var(--kort);border:1px solid var(--linje);border-radius:10px;padding:14px 16px;margin-bottom:10px}
article a{color:var(--ink);text-decoration:none;font-weight:600;font-size:17px;line-height:1.3}
article a:hover{color:var(--aksent);text-decoration:underline}
article p{margin:6px 0 0;color:var(--dim);font-size:15px}
.linje{display:flex;gap:10px;flex-wrap:wrap;font-size:12.5px;color:var(--dim);margin-bottom:4px}
.kilde{color:var(--aksent);font-weight:600}.las{border:1px solid var(--linje);border-radius:4px;padding:0 5px}
.feil{margin-top:8px;font-size:13px;color:var(--dim)}.tom{color:var(--dim);text-align:center;padding:40px}
[hidden]{display:none!important}
</style></head><body>
<header>
  <h1>Østfold-nyheter</h1>
  <div class="meta">Oppdatert __OPPDATERT__ · siste __TIMER__ timer · <span id="antall">__ANTALL__ saker</span></div>
  <div class="byer js-only" id="byer"__BYSKJUL__>__BYER__</div>
  <div class="verktoy js-only">
    <input type="search" id="sok" placeholder="Søk i titler og ingresser …">
    <label class="gratis js-only"><input type="checkbox" id="gratis"> Bare gratis kilder</label>
  </div>
  <div class="chips js-only" id="chips">__KILDER__</div>
  __FEIL__
</header>
<main id="liste">
__LISTE__
<div class="tom" id="ingen" hidden>Ingen saker passer filteret.</div>
</main>
<script>
(function(){
  try{
    document.documentElement.className="js";
    var store={get:function(k,d){try{var v=localStorage.getItem(k);return v===null?d:v}catch(e){return d}},
               set:function(k,v){try{localStorage.setItem(k,v)}catch(e){}}};
    var valgtBy=document.querySelector(".by")?store.get("valgtBy","Alle"):"Alle", skjult={};
    try{JSON.parse(store.get("skjulteKilder","[]")).forEach(function(k){skjult[k]=1})}catch(e){}
    var arts=[].slice.call(document.querySelectorAll("article")),
        dager=[].slice.call(document.querySelectorAll(".dag")),
        byKnapper=[].slice.call(document.querySelectorAll(".by")),
        chips=[].slice.call(document.querySelectorAll(".chip")),
        sok=document.getElementById("sok"), gratis=document.getElementById("gratis");
    function vis(){
      var q=sok.value.trim().toLowerCase(), g=gratis.checked, n=0;
      byKnapper.forEach(function(b){b.setAttribute("aria-pressed",b.getAttribute("data-by")===valgtBy)});
      chips.forEach(function(c){c.setAttribute("aria-pressed",!skjult[c.getAttribute("data-k")])});
      arts.forEach(function(a){
        var ok=(valgtBy==="Alle"||a.getAttribute("data-by")===valgtBy)&&!skjult[a.getAttribute("data-k")]
             &&!(g&&a.getAttribute("data-b")==="1")&&(!q||a.textContent.toLowerCase().indexOf(q)>=0);
        a.hidden=!ok; if(ok)n++;
      });
      dager.forEach(function(d){var el=d.nextElementSibling,synlig=false;
        while(el&&el.tagName==="ARTICLE"){if(!el.hidden){synlig=true;break}el=el.nextElementSibling}
        d.hidden=!synlig});
      document.getElementById("antall").textContent=n+" saker";
      document.getElementById("ingen").hidden=n>0||arts.length===0;
    }
    document.getElementById("byer").addEventListener("click",function(e){
      var b=e.target.closest?e.target.closest(".by"):null; if(!b)return;
      valgtBy=b.getAttribute("data-by"); store.set("valgtBy",valgtBy); vis()});
    document.getElementById("chips").addEventListener("click",function(e){
      var c=e.target.closest?e.target.closest(".chip"):null; if(!c)return;
      var k=c.getAttribute("data-k"); if(skjult[k])delete skjult[k]; else skjult[k]=1;
      store.set("skjulteKilder",JSON.stringify(Object.keys(skjult))); vis()});
    sok.addEventListener("input",vis); gratis.addEventListener("change",vis);
    vis();
  }catch(err){document.documentElement.className="";}
})();
</script></body></html>"""


def main():
    ap = argparse.ArgumentParser(description="Reklamefri Østfold-nyhetsoversikt")
    ap.add_argument("--timer", type=int, default=72)
    ap.add_argument("--ikke-aapne", action="store_true")
    ap.add_argument("--ut", default=str(UT), help="hvor HTML-filen skal lagres")
    a = ap.parse_args()

    naa = datetime.now(timezone.utc)
    alle, feil, sett = [], [], set()
    with ThreadPoolExecutor(8) as pool:
        for kilde, data, err in pool.map(hent, KILDER):
            # En kilde kan ha egen tidsgrense med "timer": f.eks. 336 = 14 dager
            grense = naa - timedelta(hours=kilde.get("timer", a.timer))
            if err:
                feil.append((kilde["navn"], err)); continue
            try:
                saker = tolk(kilde, data)
            except ET.ParseError as e:
                feil.append((kilde["navn"], f"ugyldig RSS: {e}")); continue
            for s in saker:
                k = nokkel(s["tittel"])
                if k in sett or (s["tid"] and s["tid"] < grense):
                    continue
                sett.add(k); alle.append(s)

    alle.sort(key=lambda s: s["tid"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    ut = Path(a.ut)
    ut.parent.mkdir(parents=True, exist_ok=True)
    ut.write_text(bygg_side(alle, feil, a.timer), encoding="utf-8")
    print(f"{len(alle)} saker lagret i {ut}")
    for n, f in feil:
        print(f"  ! {n}: {f}", file=sys.stderr)
    if not a.ikke_aapne:
        webbrowser.open(ut.resolve().as_uri())


if __name__ == "__main__":
    main()
