// Cheap commands are handled in the page and never reach a model: replay, play X, loop X, stop, and the decision on
// the latest answer (keep X / yes, no, undo).
// A command must be the whole utterance (polite filler aside). Anything longer is a request for the composer,
// so "play a jazzier version" or "stop using so many open strings" is never mistaken for a command.
(function (root) {
  const LEAD = /^(?:(?:ok|okay|alright|and|now|so|just|please|hey|salieri|can you|could you|would you)\s+)+/;
  const TAIL = /(?:\s+(?:please|now|thanks|thank you|for me))+$/;
  const STOP = /^(?:stop|quiet|stop (?:it|that|playing|the music))$/;
  const REPLAY = /^(?:again|replay|one more time|play (?:it |them |that |those )?again|play (?:them )?all(?: again)?)$/;
  const PICK = /^(play|loop|hear|let me hear)\s+(?:version\s+|option\s+|candidate\s+)?([abc])(?:\s+again)?$/;
  // "keep that", "save it", "remember that one", "keep B": the same as pressing Keep. No letter = the one just heard.
  const KEEP = /^(?:keep|save|remember|accept|use|go with|i ll take|take)\s+(?:(?:version|option|candidate)\s+)?(it|that|this|that one|this one|[abc])$/;
  // Thumbs up or down on the latest answer, and taking a decision back.
  const YES = /^(?:yes|yeah|yep|accept|accept it|sounds good|that sounds good|thumbs up|i like it|i like that|perfect|love it)$/;
  const NO = /^(?:no|nope|reject|reject it|reject that|thumbs down|none of these|none of them|neither|neither of them|i don t like it|not that)$/;
  const SPEED = /^(?:play (?:it |that )?)?(?:at )?(half|three quarter|three quarters|normal|full) speed$/;
  const UNDO = /^(?:undo|undo that|take that back|take it back)$/;

  function parseCommand(text) {
    const t = String(text || '').toLowerCase().replace(/[^a-z ]/g, ' ').replace(/\s+/g, ' ').trim()
      .replace(LEAD, '').replace(TAIL, '').trim();
    if (t === 'pause') return {kind: 'pause'};
    if (STOP.test(t)) return {kind: 'stop'};
    if (REPLAY.test(t)) return {kind: 'replay'};
    const m = t.match(PICK);
    if (m) return {kind: m[1] === 'loop' ? 'loop' : 'play', pick: m[2]};
    const k = t.match(KEEP);
    if (k) return {kind: 'keep', pick: k[1].length === 1 ? k[1] : null};
    if (YES.test(t)) return {kind: 'keep', pick: null};
    if (NO.test(t)) return {kind: 'reject'};
    if (UNDO.test(t)) return {kind: 'undo'};
    const sp = t.match(SPEED);
    if (sp) return {kind: 'speed', rate: sp[1] === 'half' ? 0.5 : sp[1].startsWith('three') ? 0.75 : 1};
    return null;
  }

  root.parseCommand = parseCommand;
  if (typeof module !== 'undefined') module.exports = {parseCommand};
})(typeof window !== 'undefined' ? window : globalThis);
