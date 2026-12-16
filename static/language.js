// Language is local to this player; never submit it as a station setting.
const english = new Map(Object.entries({
  "Sender für alle stoppen und Grafikspeicher freigeben":"Stop the station for everyone and release GPU memory",
  "Sender für alle ausschalten":"Switch off for everyone", "Abspielen / Stopp":"Play / Stop",
  "Abspielen":"Play", "Wiedergabe stoppen":"Stop playback", "Wiedergabe blockiert":"Playback blocked",
  "Nächster Titel":"Next track", "Lautstärke":"Volume", "Als Nächstes":"Up next",
  "Flash Nachrichten":"Flash News", "Berlin · Deutschland · Welt":"Berlin · Germany · World",
  "Unterschiedliche Meldungen in den letzten 24 Stunden":"Unique stories in the past 24 hours",
  "Dein Programm":"Program settings", "Schnellauswahl":"Quick picks", "Textmodell · OpenCode":"Language model · OpenCode",
  "Varianz":"Variation", "Vorgabe":"Stay close", "Genre-Mix":"Genre mix", "Gesang":"Vocals",
  "Passend zum Genre":"Match the genre", "Deutsch":"German", "Englisch":"English",
  "Tempo (BPM)":"Tempo (BPM)", "Länge":"Duration", "Auto · bis 5 Minuten":"Auto · up to 5 minutes",
  "Eigener Prompt (optional)":"Custom prompt (optional)", "Programm übernehmen":"Apply settings",
  "z. B. „warme weibliche Stimme, Text über Regen in Moabit, viel Rhodes“":"e.g. warm female vocals, rain in Berlin, plenty of Rhodes",
  "Das aktuelle Stück läuft zu Ende. Bis das neue Genre bereit ist, bleibt fertige Musik in Reserve.":
    "The current track plays out. Finished tracks stay in reserve until the new music is ready.",
  "Zuletzt gespielt":"Recently played", "Downloads bleiben bis zum Verlassen der Liste oder zum Dienstneustart verfügbar.":
    "Downloads expire when tracks leave the list or the service restarts.",
  "Stream für VLC, Handy & Co.:":"Stream for VLC, mobile and more:", "Änderungen noch nicht aktiv":"Changes not applied",
  "Noch nicht übernommen · auf Sendung:":"Not applied yet · on air:",
  "Zufall":"Shuffle", "Frei (nur eigener Prompt)":"Custom prompt only", "Frei":"Custom",
  "Spezial":"Special", "Klassik & Film":"Classical & Film", "Jazz, Folk & Welt":"Jazz, Folk & World",
  "STARTET":"STARTING", "Jetzt läuft":"Now playing", "Im Studio":"In the studio", "Live aus Berlin":"Live from Berlin",
  "Hörer":"listening", "Studio in Bereitschaft":"Studio on standby", "bereit":"ready", "unbekannt":"unknown",
  "wach":"awake", "wird geweckt":"waking up", "nicht erreichbar":"unreachable",
  "Jetzt auf Sendung · Kerstin & Thorsten":"On air · Kerstin & Thorsten", "Sendefertig · nach diesem Titel":"Ready · after this track",
  "Keine neuen Meldungen":"No new stories", "Prüfung in":"checking in", "Start bei zwei fertigen Folgetiteln":"Starts with two tracks queued",
  "Redaktion wartet auf die nächste Musikrunde":"Newsroom on standby until the next music block",
  "Kerstin & Thorsten · Berlin, Welt und Wetter":"Kerstin & Thorsten · Berlin, world news and weather",
  "Nachrichten und Wetter werden zusammengestellt …":"Collecting news and weather …",
  "Kerstin und Thorsten sprechen die Nachrichten ein …":"Recording Kerstin and Thorsten …",
  "Nachrichten gerade nicht verfügbar – Musik läuft weiter.":"News unavailable – the music continues.",
  "Redaktion & Quellen":"Credits & sources", "Klangbeschreibung":"Sound description", "Manuskript":"Transcript", "Songtext":"Lyrics",
  "Gleich geht’s los":"Starting up", "Der nächste Titel entsteht gerade.":"The next track is being produced.",
  "Drück auf Play, um den Sender zu starten.":"Press Play to start the station.",
  "Reserve bis zum Wechsel":"Reserve track", "fertig":"ready", "als Nächstes":"up next", "wartet":"queued",
  "komponiert":"composing", "plant Tempo & Tonart":"planning tempo and key", "schreibt die Noten":"writing the score",
  "rendert Audio":"rendering audio", "Textmodell schreibt Titel, Beschreibung und Songtext":"Writing title, description and lyrics",
  "wartet auf die Workstation":"waiting for the workstation", "Gleich …":"Coming up …",
  "Titel wird geschrieben …":"Writing title …", "Die Produktion startet …":"Production is starting …",
  "Hier erscheinen die nächsten Titel, sobald du startest.":"Your queue will appear here when you start playback.",
  "LÄUFT":"LIVE", "Noch nichts gesendet.":"No tracks played yet.", "Dienst nicht erreichbar":"Service unavailable",
  "Das nächste Lied ist noch nicht fertig.":"The next track is not ready yet.",
  "Erweitert":"Advanced", "Sprachmodell · Nachrichten":"Speech model · news",
  "Piper · Sender-CPU":"Piper · station CPU", "Fish S2 Pro · Workstation GPU":"Fish S2 Pro · workstation GPU",
  "Pocket TTS · Sender-CPU":"Pocket TTS · station CPU",
  "Fish S2 Pro tauscht vor jeder Nachrichtensendung ACE Music aus dem Grafikspeicher. Die Musikproduktion pausiert so lange.":
    "Fish S2 Pro swaps ACE Music out of GPU memory for every bulletin. Music production pauses meanwhile.",
  "Grafikkarte wird für Fish S2 Pro freigemacht …":"Freeing GPU memory for Fish S2 Pro …",
  "Fish S2 Pro spricht die Nachrichten, ACE Music pausiert …":"Fish S2 Pro is voicing the news, ACE Music paused …"
}));
function tr(text) {
  return document.documentElement.lang === "en" ? english.get(text) ?? text : text;
}
function studioStatus(s) {
  if (document.documentElement.lang !== "en") return s.status;
  const pending = s.queue.find(t => t.status !== "bereit");
  if (s.error) return "Production delayed";
  if (!pending) return "Studio ready";
  if (pending.status === "wartet") return "Waiting for studio · " + tr(s.workstation);
  return pending.status === "schreibt" ? "Writing track" : "Producing " + pending.title;
}
function initLanguage() {
  const updates = [];
  for (const el of document.querySelectorAll("main *")) {
    for (const attr of ["aria-label","placeholder","title"]) {
      const src = el.getAttribute(attr);
      if (english.has(src)) updates.push(()=>el.setAttribute(attr,tr(src)));
    }
    for (const node of el.childNodes) {
      if (node.nodeType !== Node.TEXT_NODE) continue;
      const src = node.data, key = src.trim();
      if (english.has(key)) updates.push(()=>{node.data=src.replace(key,tr(key));});
    }
  }
  $("lang").value = localStorage.flashLanguage === "en" ? "en" : "de";
  function applyLanguage() {
    document.documentElement.lang = $("lang").value;
    updates.forEach(fn=>fn());
    renderGenres();
    setPlayIcon();
    if (S) render(S);
  }
  $("lang").onchange = () => {localStorage.flashLanguage = $("lang").value; applyLanguage();};
  applyLanguage();
}
