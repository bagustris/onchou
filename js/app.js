// app.js -- orchestrator wiring data/words.json + PitchDiagram + PitchDetect +
// MoraSegment + ReferenceAudio into the word-card UI described in the design
// spec's "UI flow" section. Owns DOM/state; every other js/*.js module is a
// pure or thin-wrapper dependency loaded before this file.
(function () {
  'use strict';

  var els = {
    unsupportedNotice: document.getElementById('unsupported-notice'),
    unsupportedNoticeText: document.getElementById('unsupported-notice-text'),
    quiz: document.getElementById('quiz'),
    wordText: document.getElementById('word-text'),
    wordReading: document.getElementById('word-reading'),
    wordReadingParticle: document.getElementById('word-reading-particle'),
    targetDiagram: document.getElementById('target-diagram'),
    playBtn: document.getElementById('play-btn'),
    playBtnNote: document.getElementById('play-btn-note'),
    learnerDiagramRow: document.getElementById('learner-diagram-row'),
    learnerDiagram: document.getElementById('learner-diagram'),
    playbackRow: document.getElementById('playback-row'),
    compareBtn: document.getElementById('compare-btn'),
    playAttemptBtn: document.getElementById('play-attempt-btn'),
    playbackNote: document.getElementById('playback-note'),
    contourRow: document.getElementById('contour-row'),
    contourGraph: document.getElementById('contour-graph'),
    fallFeedback: document.getElementById('fall-feedback'),
    moraFeedback: document.getElementById('mora-feedback'),
    scoreText: document.getElementById('score-text'),
    detectMessage: document.getElementById('detect-message'),
    micMessage: document.getElementById('mic-message'),
    recIndicator: document.getElementById('rec-indicator'),
    recordBtn: document.getElementById('record-btn'),
    retryBtn: document.getElementById('retry-btn'),
    nextBtn: document.getElementById('next-btn'),
    btnSettings: document.getElementById('btn-settings'),
    btnSettingsClose: document.getElementById('btn-settings-close'),
    settingsOverlay: document.getElementById('settings-overlay'),
    settingsPanel: document.getElementById('settings-panel'),
    settingAutoPlay: document.getElementById('setting-auto-play'),
    settingShowContour: document.getElementById('setting-show-contour'),
    settingParticleMode: document.getElementById('setting-particle-mode'),
    settingLevelButtons: Array.prototype.slice.call(
      document.querySelectorAll('#setting-level .segmented-btn')
    ),
    installButton: document.getElementById('btn-install'),
    installHint: document.getElementById('settings-install-hint'),
  };

  // The conventional citation particle for pitch-accent practice (NHK accent
  // dictionary / OJAD convention) -- see the particle-mode design spec for
  // why が and no alternative is offered.
  var PARTICLE_MORA = 'が';

  var words = [];
  var currentWord = null;
  // Snapshotted from SettingsManager.get('particleMode') in renderWord(), not
  // re-read live elsewhere -- so the "＋ が" suffix shown on the card and
  // what handleTrace() actually scores can never disagree for a single word
  // on screen, even if the learner toggles the setting mid-card. Same
  // "settings changes apply from the next word" convention `level` and
  // `autoPlayReference` already follow.
  var particleModeForWord = false;
  var isRecording = false;
  // recordingActive covers the FULL span from clicking Record until
  // handleTrace() finishes processing -- including the async window where
  // startRecording()'s promise is still pending on the mic-permission
  // prompt, which isRecording (only set true once that promise resolves)
  // does not cover. Next/Play are disabled for this whole span so a word
  // switch can never happen mid-recording; recordingWord snapshots which
  // word the in-flight recording actually belongs to, so a race that still
  // somehow got through can't score a trace against the wrong word.
  var recordingActive = false;
  var recordingWord = null;
  // True if the tab was hidden at any point during the recording span.
  // Chrome (and other browsers) throttle setInterval to ~1Hz in a hidden
  // tab, so pitch-detect.js's 20ms polling collapses to ~1 frame/second
  // there: the trace still segments and scores, but off 2-3 frames instead
  // of ~150, which is noise dressed up as a result. Scoring that silently
  // would teach the learner the wrong thing about their own pronunciation,
  // so handleTrace() reports it instead. See pitch-detect.js's header.
  var recordingWasHidden = false;
  // Set once (permanently) when no Japanese voice exists on this device at
  // all -- distinguishes that permanent condition from a transient per-click
  // playback failure, both of which write to els.playBtnNote (see
  // disablePlayButton and the Play click handler's .catch).
  var playPermanentlyUnavailable = false;

  // Playback of the learner's own take. `attemptSeq` is bumped for every
  // recording started; PitchDetect's onAudio callback carries the sequence
  // number its recording began with, so a Blob that arrives after the
  // learner has already hit Retry or Next (MediaRecorder flushes
  // asynchronously, so this ordering is normal, not exotic) is discarded
  // instead of being offered as playback of the attempt now on screen.
  var attemptSeq = 0;
  var attemptAudioUrl = null;
  var attemptAudio = null;
  var comparing = false;

  // Selection is delegated to js/word-select.js: the learner's chosen level
  // caps word length, and the pick is balanced across whichever accent
  // patterns that level makes available (heiban otherwise dominates the
  // pool -- see that module's header and the learning-progression design
  // spec). `currentWord` is passed as `exclude` so "Next word" can't hand
  // back the word already on screen -- a real possibility whenever the
  // chosen level's pool for a pattern is small (a single-word odaka bucket
  // at level "2" would otherwise repeat on every other draw).
  function pickNextWord() {
    return WordSelect.pickWord(words, SettingsManager.get('level'), null, currentWord);
  }

  function moraCountFor(word) {
    return PitchDiagram.moraSplit(word.reading).length;
  }

  function targetLevelsFor(word) {
    return PitchDiagram.pitchLevels(moraCountFor(word), word.accentNum);
  }

  // Resets everything that reflects a previous recording attempt, without
  // touching which word is loaded -- used both when loading a brand-new
  // word and before a Retry re-recording.
  function resetAttemptUI() {
    releaseAttemptAudio();
    els.learnerDiagramRow.hidden = true;
    els.learnerDiagram.innerHTML = '';
    els.contourRow.hidden = true;
    els.contourGraph.innerHTML = '';
    els.fallFeedback.hidden = true;
    els.fallFeedback.textContent = '';
    els.fallFeedback.className = 'fall-feedback';
    els.moraFeedback.hidden = true;
    els.moraFeedback.innerHTML = '';
    els.scoreText.hidden = true;
    els.scoreText.textContent = '';
    els.detectMessage.hidden = true;
    els.micMessage.hidden = true;
    els.retryBtn.hidden = true;
    els.recordBtn.hidden = false;
    els.recordBtn.disabled = false;
    els.recordBtn.textContent = 'Record';
    // Only clear a TRANSIENT play-error note here -- a PERMANENT
    // "no Japanese voice on this device" note (see disablePlayButton) must
    // survive a word change, since that condition doesn't change per word
    // and the button stays disabled for the whole session; blindly clearing
    // playBtnNote on every word/retry would erase that explanation while
    // leaving the button visibly disabled with no reason shown.
    if (!playPermanentlyUnavailable) {
      els.playBtnNote.hidden = true;
      els.playBtnNote.textContent = '';
    }
  }

  function renderWord(word) {
    // A reference utterance for the PREVIOUS word may still be speaking (or
    // queued): speechSynthesis has its own queue, so without this the old
    // word is spoken over the new one, or after it.
    ReferenceAudio.cancel();
    currentWord = word;
    particleModeForWord = SettingsManager.get('particleMode');
    els.wordText.textContent = word.word;
    els.wordReading.textContent = word.reading;
    els.wordReadingParticle.hidden = !particleModeForWord;
    var levels = targetLevelsFor(word);
    els.targetDiagram.innerHTML = PitchDiagram.renderSVG(levels, { variant: 'target' });
    resetAttemptUI();
    if (SettingsManager.get('autoPlayReference')) playReference();
  }

  function nextWord() {
    var word = pickNextWord();
    if (word) {
      renderWord(word);
      return;
    }
    // No word survived the level filter. Can't happen with the shipped
    // data/words.json (the narrowest level, "2", still has 291 words), but
    // silently doing nothing on a "Next word" tap would be a dead-end with
    // no explanation if that ever changed -- say so instead.
    els.detectMessage.hidden = false;
    els.detectMessage.textContent = 'No words available at this practice level -- widen it in Settings.';
  }

  // ---- Reference audio ("▶ Play") ----

  function setupReferenceAudio() {
    if (!ReferenceAudio.supported()) {
      disablePlayButton('speechSynthesis is not supported in this browser.');
      return;
    }
    ReferenceAudio.readyVoices().then(function () {
      if (!ReferenceAudio.hasJapaneseVoice()) {
        disablePlayButton('No Japanese voice found on this device/browser.');
      }
    });
    els.playBtn.addEventListener('click', function () {
      playReference();
    });
  }

  // Speaks the current word's reading -- shared by the "▶ Play" button and,
  // when the auto-play setting is on, renderWord()'s new-word path. Snapshots
  // `reading` synchronously at call time rather than re-reading
  // currentWord.reading once readyVoices() resolves: readyVoices() can take
  // up to VOICES_TIMEOUT_MS on a browser's first use (the voice list loads
  // asynchronously), and without a snapshot a word change during that wait
  // could end up speaking the wrong word.
  function playReference() {
    if (!currentWord) return;
    var word = currentWord;
    var reading = word.reading + (particleModeForWord ? PARTICLE_MORA : '');
    ReferenceAudio.readyVoices().then(function () {
      // Recording started, or the word changed, during that wait: cancel()
      // had nothing to stop yet, so speaking now would be picked up by the
      // mic, or play the old word over the new one.
      if (recordingActive || word !== currentWord) return;
      return ReferenceAudio.speak(reading);
    }).catch(function (err) {
      els.playBtnNote.hidden = false;
      els.playBtnNote.textContent = (err && err.message) || 'Could not play reference audio.';
    });
  }

  function disablePlayButton(noteText) {
    playPermanentlyUnavailable = true;
    els.playBtn.disabled = true;
    els.playBtn.classList.add('disabled');
    els.playBtnNote.hidden = false;
    els.playBtnNote.textContent = noteText;
  }

  // ---- Playback of the learner's own attempt ----

  // One reused <audio> element rather than one per take: a fresh element per
  // attempt would leak both the element and (on some browsers) its decoder
  // until GC, and reusing it keeps any user-set volume across attempts.
  function attemptAudioEl() {
    if (!attemptAudio) {
      attemptAudio = new Audio();
      attemptAudio.preload = 'auto';
    }
    return attemptAudio;
  }

  // Drops whatever recording is currently held. Must run on every path that
  // ends an attempt (new word, Retry, a fresh Record) -- an object URL is a
  // reference the browser keeps the whole Blob alive for until it's revoked,
  // so not revoking here would retain every take of the session.
  function releaseAttemptAudio() {
    comparing = false;
    // Invalidate any recording still being flushed for the attempt being
    // dropped: Retry doesn't start a new recording (so nothing else bumps
    // the sequence), and a Blob landing a moment later would otherwise be
    // offered as playback of an attempt that has just been cleared.
    attemptSeq++;
    if (attemptAudio) {
      try { attemptAudio.pause(); } catch (e) { /* ignore */ }
      attemptAudio.removeAttribute('src');
      // Detach the old media resource properly -- without load(), the
      // element keeps the previous src's decoded state, and the revoked
      // object URL below can resurface as a stale 'error' on the next play.
      try { attemptAudio.load(); } catch (e) { /* ignore */ }
    }
    if (attemptAudioUrl) {
      URL.revokeObjectURL(attemptAudioUrl);
      attemptAudioUrl = null;
    }
    els.playbackRow.hidden = true;
    els.playbackNote.hidden = true;
    els.playbackNote.textContent = '';
    setPlaybackButtonsDisabled(false);
  }

  // Playback can fail two very different ways, and telling them apart is the
  // difference between "tap again" and "this take is unusable": the browser's
  // autoplay policy rejects with NotAllowedError when play() wasn't reached
  // from a user gesture (which is what happens to the second leg of Compare
  // on stricter settings, since it starts after the reference finishes
  // speaking), whereas a decode/network failure means the recording itself
  // is no good.
  function playbackErrorText(err) {
    if (err && err.name === 'NotAllowedError') {
      return 'Your browser blocked playback -- tap "▶ Your voice" to hear your attempt.';
    }
    return 'Could not play the recording.';
  }

  function showPlaybackNote(err) {
    els.playbackNote.hidden = false;
    els.playbackNote.textContent = playbackErrorText(err);
  }

  function setPlaybackButtonsDisabled(disabled) {
    els.compareBtn.disabled = disabled;
    els.playAttemptBtn.disabled = disabled;
  }

  // Called by PitchDetect once the take has been flushed. `seq` is the
  // attempt this Blob belongs to (see attemptSeq above).
  function receiveAttemptAudio(blob, seq) {
    if (seq !== attemptSeq || !blob) return;
    attemptAudioUrl = URL.createObjectURL(blob);
    attemptAudioEl().src = attemptAudioUrl;
    els.playbackRow.hidden = false;
  }

  // Upper bound on how long a playback is allowed to be considered "still
  // going". Recording itself is capped at PitchDetect's MAX_DURATION_MS (3s),
  // so a take can never legitimately outlast this -- and media events are not
  // dependable enough to wait on unconditionally: on a machine with no
  // working audio output, play() never settles and neither 'playing' nor
  // 'ended' ever fires (verified in-browser), which would otherwise leave
  // Compare's buttons disabled forever with no error shown.
  var ATTEMPT_PLAY_CAP_MS = 5000;

  // Plays the held recording, resolving when it finishes (or rejecting if
  // the browser refuses to play it -- notably an autoplay block on the
  // second leg of Compare, which starts outside the original click gesture).
  // Also resolves, rather than hanging, once ATTEMPT_PLAY_CAP_MS has passed.
  function playAttempt() {
    if (!attemptAudioUrl) return Promise.reject(new Error('No recording to play.'));
    var audio = attemptAudioEl();
    return new Promise(function (resolve, reject) {
      var settled = false;
      var capTimer = setTimeout(function () {
        if (settled) return;
        settled = true;
        cleanup();
        resolve();
      }, ATTEMPT_PLAY_CAP_MS);
      function cleanup() {
        clearTimeout(capTimer);
        audio.removeEventListener('ended', onEnded);
        audio.removeEventListener('error', onError);
      }
      function onEnded() {
        if (settled) return;
        settled = true;
        cleanup();
        resolve();
      }
      function onError() {
        if (settled) return;
        settled = true;
        cleanup();
        // A media-element error (decode failure, revoked URL) -- deliberately
        // NOT named NotAllowedError, so playbackErrorText() reports it as a
        // bad recording rather than telling the learner to tap again.
        reject(new Error('Could not play the recording.'));
      }
      audio.addEventListener('ended', onEnded);
      audio.addEventListener('error', onError);
      try { audio.currentTime = 0; } catch (e) { /* not yet seekable -- starts at 0 anyway */ }
      var started = audio.play();
      if (started && typeof started.catch === 'function') {
        started.catch(function (err) {
          if (settled) return;
          settled = true;
          cleanup();
          reject(err);
        });
      }
    });
  }

  // Reference-then-attempt, back to back with a short gap. The comparison is
  // the point of playback -- hearing either clip alone tells the learner far
  // less than hearing the drop land in two different places -- so this, not
  // the single "Your voice" button, is the primary control.
  var COMPARE_GAP_MS = 350;

  // Hard cap on how long Compare waits for the reference leg. speechSynthesis
  // does not reliably fire 'end': a remote (network) voice with no working
  // audio path can leave speak()'s promise pending forever, which -- since
  // Compare disables both buttons while it runs -- would leave playback
  // permanently unusable with no error shown. Verified in-browser: without
  // this, the buttons never re-enabled. The cap is generous enough for any
  // single word (the longest entries are 5-6 moras, well under a second of
  // speech) plus voice-list loading.
  var REFERENCE_TIMEOUT_MS = 3000;

  // Resolves with `promise`'s result, or with null once `ms` has elapsed --
  // never rejects, so a caller can use it as a "best-effort, bounded" step.
  function withTimeout(promise, ms) {
    return new Promise(function (resolve) {
      var settled = false;
      var timer = setTimeout(function () {
        if (settled) return;
        settled = true;
        resolve(null);
      }, ms);
      promise.then(function (value) {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        resolve(value);
      }, function () {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        resolve(null);
      });
    });
  }

  // `seq` snapshots attemptSeq at the moment Compare was clicked. Record,
  // Retry, and a fresh word change all bump attemptSeq (via
  // releaseAttemptAudio) and already reset `comparing`/the playback buttons
  // themselves -- so every continuation below bails out once `seq` no
  // longer matches the live attempt, instead of a stale chain (started
  // against an attempt that's since been discarded) re-hiding/re-showing
  // playback UI that now belongs to a different, unrelated attempt. Without
  // this guard, clicking Record while Compare is still speaking lets the
  // old chain's rejected playAttempt() surface a "Could not play the
  // recording" note against the row for the NEW attempt.
  function compareWithReference() {
    if (comparing || !attemptAudioUrl || !currentWord) return;
    comparing = true;
    var seq = attemptSeq;
    setPlaybackButtonsDisabled(true);
    els.playbackNote.hidden = true;
    els.playbackNote.textContent = '';

    var reading = currentWord.reading + (particleModeForWord ? PARTICLE_MORA : '');
    // A missing, failed, or silently-hanging reference voice must not swallow
    // the learner's own playback -- both the .catch and the timeout fall
    // through to the attempt rather than aborting the compare.
    var referenceLeg = playPermanentlyUnavailable
      ? Promise.resolve(null)
      : withTimeout(
        ReferenceAudio.readyVoices().then(function () { return ReferenceAudio.speak(reading); }),
        REFERENCE_TIMEOUT_MS
      );

    referenceLeg
      .then(function () {
        if (seq !== attemptSeq) return;
        // If the utterance is still going (i.e. the timeout above won the
        // race), stop it so the two clips don't talk over each other.
        ReferenceAudio.cancel();
      })
      .then(function () {
        if (seq !== attemptSeq) return;
        return new Promise(function (resolve) { setTimeout(resolve, COMPARE_GAP_MS); });
      })
      .then(function () {
        if (seq !== attemptSeq) return;
        return playAttempt();
      })
      .catch(function (err) {
        if (seq !== attemptSeq) return;
        showPlaybackNote(err);
      })
      .then(function () {
        if (seq !== attemptSeq) return;
        comparing = false;
        setPlaybackButtonsDisabled(false);
      });
  }

  function setupPlayback() {
    els.playAttemptBtn.addEventListener('click', function () {
      if (comparing) return;
      // Stop any reference utterance first, so the two don't overlap into an
      // unintelligible mush.
      ReferenceAudio.cancel();
      // Same staleness guard as compareWithReference(): a Record/Retry that
      // lands while this play() is still pending already resets the
      // playback row itself, so a rejection arriving afterward (e.g.
      // pause()-during-load producing an AbortError) must not re-show a
      // note against an attempt that's no longer on screen.
      var seq = attemptSeq;
      playAttempt().catch(function (err) {
        if (seq !== attemptSeq) return;
        showPlaybackNote(err);
      });
    });
    els.compareBtn.addEventListener('click', compareWithReference);
  }

  // ---- Recording / scoring ----

  function handleTrace(trace) {
    isRecording = false;
    recordingActive = false;
    els.recIndicator.hidden = true;
    els.recordBtn.textContent = 'Record';
    els.recordBtn.disabled = false;
    els.retryBtn.hidden = false;
    els.nextBtn.disabled = false;
    els.playBtn.disabled = playPermanentlyUnavailable;

    // Use the word this recording was actually FOR, snapshotted when
    // recording started -- not the live `currentWord`, which Next/Play
    // being disabled for the whole recordingActive span should normally
    // keep in sync anyway, but this is the belt-and-suspenders half of that
    // fix: even if some other path still let the word change mid-recording,
    // scoring stays correct rather than silently comparing against the
    // wrong word's pattern.
    var word = recordingWord || currentWord;
    recordingWord = null;
    // No word loaded at all (only reachable if a recording somehow started
    // before data/words.json resolved) -- say so rather than throwing inside
    // moraCountFor(null) and leaving the UI stuck with no explanation.
    if (!word) {
      els.detectMessage.hidden = false;
      els.detectMessage.textContent = 'No word is loaded -- reload the page and try again.';
      return;
    }
    // Captured in a hidden/backgrounded tab: the trace is far too sparse to
    // mean anything (see recordingWasHidden). Say so instead of drawing a
    // diagram and a score off a handful of frames. Playback, if it arrives,
    // stays available -- MediaRecorder is not throttled the way timers are,
    // so the learner can still hear what was captured.
    if (recordingWasHidden) {
      recordingWasHidden = false;
      els.detectMessage.hidden = false;
      els.detectMessage.textContent =
        'This tab was in the background while recording, so the pitch trace is too sparse to score -- keep onchou visible and try again.';
      return;
    }

    var moraCount = moraCountFor(word);
    // In particle mode the learner said the word PLUS が, so the recording
    // has one more real mora to segment/score than the word itself has --
    // see the particle-mode design spec's "Key existing fact" section for
    // why the target side needs no equivalent change.
    var scoringMoraCount = particleModeForWord ? moraCount + 1 : moraCount;
    // The morae let segmentByMora tell a heavy first syllable (きんえん,
    // びょういん), which natives say without the usual initial rise, from a
    // light one -- see heavyInitial in js/mora-segment.js.
    var morae = PitchDiagram.moraSplit(word.reading);
    if (particleModeForWord) morae = morae.concat([PARTICLE_MORA]);
    var segmented = MoraSegment.segmentByMora(trace, scoringMoraCount, { morae: morae });
    var learnerPattern = segmented.pattern;

    // spanStart is null only when there were literally zero voiced frames --
    // silence, a muted mic, or a doomed take. Deliberately NOT "every mora
    // in the pattern came out unclear" (see the allUnclear branch right
    // below for that case) -- a take with voiced frames but no scoreable
    // pattern is a different situation with a different message.
    if (segmented.spanStart == null) {
      els.detectMessage.hidden = false;
      els.detectMessage.textContent = "Couldn't detect your voice clearly -- try again.";
      return;
    }

    // Voice WAS detected (spanStart above is non-null), but mora-segment.js
    // found nothing scoreable: either scoringMoraCount is 1 (a single mora
    // has no OTHER mora to be relatively higher/lower than -- always
    // 'unclear', no matter how well the mic captured it; particle mode
    // always makes this at least 2, since a word plus が is never a single
    // mora), or every mora's own pitch contrast came out too small to trust
    // (see classifyLevels' MIN_SPLIT_CENTS -- a flat/careful attempt can
    // legitimately have no detectable H/L swing). Either way, "0 of N
    // matched" would read as a failed attempt when nothing was actually
    // wrong with the recording, so this shows an accurate explanation
    // instead of a diagram/score built from an all-'unclear' pattern.
    // Playback (Compare / "Your voice") is unaffected -- it's wired to the
    // recording's own onAudio callback in startRecording(), entirely
    // independent of this scoring path.
    var allUnclear = learnerPattern.length > 0 &&
      learnerPattern.every(function (p) { return p === 'unclear'; });
    if (allUnclear) {
      els.detectMessage.hidden = false;
      els.detectMessage.textContent = scoringMoraCount === 1
        ? "This word is a single mora, so there's no relative pitch to compare -- use ⇄ Compare to check it by ear."
        : 'No clear high/low difference detected in your pitch -- try exaggerating the rise and fall and record again.';
      return;
    }

    var fullTargetLevels = targetLevelsFor(word);
    // fullTargetLevels already has moraCount + 1 entries -- the word's own
    // morae plus the trailing pseudo-mora for what follows it (H only for
    // heiban, L otherwise; see PitchDiagram.pitchLevels). In particle mode
    // the learner actually said that trailing mora (が), so it's scored for
    // real against the full, unsliced pattern; otherwise it's sliced off as
    // before, since nothing was recorded for it.
    var targetPattern = particleModeForWord ? fullTargetLevels : fullTargetLevels.slice(0, moraCount);
    var score = MoraSegment.scorePattern(learnerPattern, targetPattern);

    els.learnerDiagramRow.hidden = false;
    if (particleModeForWord) {
      // Every slot in learnerPattern is real measured data (word morae AND
      // the が mora) -- render it as-is with no decorative trailing dot,
      // unlike the non-particle branch below.
      els.learnerDiagram.innerHTML = PitchDiagram.renderSVG(learnerPattern, {
        variant: 'learner',
        trailing: false,
      });
    } else {
      // Append a trailing hollow dot to the learner diagram too, mirroring
      // the TARGET's trailing level -- purely for visual alignment with the
      // target diagram above it (same dot count, same x-positions), not a
      // claim about anything actually measured. The mic recording stops at
      // the word itself, so there's no real detected pitch for whatever
      // comes after it (see
      // ASR_JA_Vowel_Devoicing/doc/accent/2026-09-05-pitch-accent-evaluation-research-plan.md for the
      // future-data-collection note this gap motivates, and the
      // particle-mode design spec for the opt-in mode that fills it).
      var trailingLevel = fullTargetLevels[fullTargetLevels.length - 1];
      els.learnerDiagram.innerHTML = PitchDiagram.renderSVG(learnerPattern.concat([trailingLevel]), {
        variant: 'learner',
      });
    }

    if (SettingsManager.get('showContour')) {
      els.contourRow.hidden = false;
      // includeTrailing: true in particle mode -- the recorded span covers
      // moraCount + 1 real morae (word + が), not just the word, so the
      // target step-line must divide across all of fullTargetLevels rather
      // than dropping its last entry (see buildTargetSteps' doc comment).
      els.contourGraph.innerHTML = PitchContour.renderSVG(trace, fullTargetLevels, segmented, {
        includeTrailing: particleModeForWord,
      });
    }

    // Headline: where the pitch fell vs where it should (the accent IS the
    // fall, and it's what the decoder reads most reliably -- see
    // fallFeedback in js/mora-segment.js). The chips below stay as detail.
    var fall = MoraSegment.fallFeedback(learnerPattern, targetPattern, morae);
    els.fallFeedback.hidden = false;
    els.fallFeedback.textContent = fall.message;
    els.fallFeedback.className = 'fall-feedback ' +
      (fall.verdict === 'correct' || fall.verdict === 'rise-only' ? 'good' : fall.verdict === 'unclear' ? '' : 'bad');

    els.moraFeedback.hidden = false;
    els.moraFeedback.innerHTML = score.perMora.map(function (status, i) {
      // The last chip is the が mora in particle mode -- labeled が rather
      // than an unexplained extra number.
      var label = (particleModeForWord && i === score.total - 1) ? PARTICLE_MORA : (i + 1);
      return '<span class="mora-chip ' + status + '">' + label + '</span>';
    }).join('');

    els.scoreText.hidden = false;
    els.scoreText.textContent = score.matched + ' of ' + score.total + ' matched';
  }

  function startRecordingFlow() {
    resetAttemptUI();
    // Silence any reference audio before the mic opens -- an utterance still
    // playing through the speakers is picked up by the microphone and
    // analyzed as if it were the learner's own voice, which both corrupts
    // the score and (now that the take is playable) is audible in playback.
    ReferenceAudio.cancel();
    els.recordBtn.disabled = true;

    // Disable Next/Play for the WHOLE recording span, starting synchronously
    // right here -- not just after PitchDetect.startRecording()'s promise
    // resolves (isRecording only becomes true then). Without this, a click
    // on Next or Record during the async mic-permission-prompt window could
    // switch words while pitch-detect.js is still setting up the actual
    // capture for the old word.
    recordingActive = true;
    recordingWord = currentWord;
    recordingWasHidden = document.hidden === true;
    els.nextBtn.disabled = true;
    els.playBtn.disabled = true;

    var seq = ++attemptSeq;
    PitchDetect.startRecording({
      onAutoStop: function (trace) {
        handleTrace(trace);
      },
      onAudio: function (blob) {
        receiveAttemptAudio(blob, seq);
      },
    }).then(function () {
      isRecording = true;
      els.recIndicator.hidden = false;
      els.recordBtn.disabled = false;
      els.recordBtn.textContent = 'Stop';
    }).catch(function (err) {
      isRecording = false;
      recordingActive = false;
      recordingWord = null;
      els.recIndicator.hidden = true;
      els.recordBtn.disabled = false;
      els.recordBtn.textContent = 'Record';
      els.nextBtn.disabled = false;
      els.playBtn.disabled = playPermanentlyUnavailable;
      if (err && err.type === 'permission-denied') {
        els.micMessage.hidden = false;
        els.micMessage.textContent = 'Microphone access is needed to practice pronunciation -- allow it and try again.';
      } else {
        els.micMessage.hidden = false;
        els.micMessage.textContent = (err && err.message) || 'Could not start recording.';
      }
    });
  }

  function setupRecording() {
    els.recordBtn.addEventListener('click', function () {
      if (isRecording) {
        var trace = PitchDetect.stopRecording();
        handleTrace(trace);
      } else {
        startRecordingFlow();
      }
    });

    els.retryBtn.addEventListener('click', function () {
      resetAttemptUI();
    });

    // Switching tabs (or minimizing) mid-take throttles the capture timer --
    // see recordingWasHidden. Latch it for the whole recording span rather
    // than only sampling document.hidden at the start and end, since a
    // learner who tabs away and back would otherwise look like they never
    // left.
    document.addEventListener('visibilitychange', function () {
      if (recordingActive && document.hidden) recordingWasHidden = true;
    });

    els.nextBtn.addEventListener('click', function () {
      // Belt-and-suspenders: the button is already disabled for the whole
      // recordingActive span (see startRecordingFlow/handleTrace), but
      // guard here too rather than relying solely on the disabled attribute
      // blocking the click.
      if (recordingActive) return;
      nextWord();
    });

    // A mouse/touch click on ANY quiz button (Next, Retry, Play, Compare...)
    // leaves that button focused afterward. Without this, the very next
    // Space press activates that focused button instead of reaching the
    // shortcut below (the keydown handler intentionally bails out whenever
    // focus is on a button -- see its own comment), so tapping "Next word"
    // and then hitting Space to record instead silently skips another word.
    // Blurring after a POINTER-originated click (e.detail > 0; a keyboard
    // activation of a button reports e.detail === 0) restores the
    // shortcut without touching keyboard users, who never needed this.
    els.quiz.addEventListener('click', function (e) {
      if (e.detail === 0) return;
      var btn = e.target.closest && e.target.closest('button');
      if (btn) btn.blur();
    });

    // Spacebar toggles Record/Stop from anywhere on the page, so the
    // learner doesn't need to re-aim the mouse at the button between every
    // take. Skipped when focus is already on a button/input -- the browser's
    // own spacebar-activates-focused-control behavior would fire first, and
    // also calling recordBtn.click() here would double-toggle it.
    document.addEventListener('keydown', function (e) {
      if (e.repeat || e.code !== 'Space') return;
      var tag = document.activeElement && document.activeElement.tagName;
      if (tag === 'BUTTON' || tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      // Not while the settings dialog is open: focus lands on the panel
      // itself after a backdrop-adjacent click (activeElement === body), so
      // the tag check above doesn't cover it, and a spacebar there would
      // start a recording behind the modal.
      if (!els.settingsOverlay.hidden) return;
      if (els.quiz.hidden || els.recordBtn.disabled) return;
      e.preventDefault();
      els.recordBtn.click();
    });
  }

  // ---- Settings dialog ----
  //
  // A plain modal (backdrop click / Escape / close button dismiss it)
  // rather than a full focus trap -- reached by mouse/touch or Tab, same
  // scope jlpt/kotoba/jed/wanikanji's own settings dialogs use.

  function openSettings() {
    els.settingsOverlay.hidden = false;
    renderInstallRow();
    els.btnSettingsClose.focus();
  }

  function closeSettings() {
    els.settingsOverlay.hidden = true;
    els.btnSettings.focus();
  }

  // PWA install: Chrome/Edge/Android fire `beforeinstallprompt`, which is
  // stashed until the learner opens Settings. Browsers with no such event
  // (iOS Safari, desktop Safari/Firefox) get a manual "Add to Home Screen"
  // hint instead, since there's no install API to call there.
  var deferredInstallPrompt = null;

  function isStandaloneDisplay() {
    return window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;
  }

  function renderInstallRow() {
    if (isStandaloneDisplay()) {
      els.installButton.hidden = true;
      els.installHint.textContent = 'インストール済み — Already installed';
      els.installHint.hidden = false;
      return;
    }
    if (deferredInstallPrompt) {
      els.installButton.hidden = false;
      els.installHint.hidden = true;
      return;
    }
    els.installButton.hidden = true;
    var isIOS = /iphone|ipad|ipod/i.test(navigator.userAgent);
    els.installHint.textContent = isIOS
      ? '共有ボタン → ホーム画面に追加 — Share button → Add to Home Screen'
      : 'ブラウザメニューの「インストール」から追加できます — Use your browser menu → Install app';
    els.installHint.hidden = false;
  }

  // Reflects the stored level on the segmented control. Also used at setup
  // time, so the markup's hardcoded `.active` (on "All", the default) is
  // corrected to whatever the learner actually chose last session.
  function syncLevelButtons() {
    var level = SettingsManager.get('level');
    els.settingLevelButtons.forEach(function (btn) {
      var active = btn.dataset.value === level;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-checked', active ? 'true' : 'false');
    });
  }

  function setupSettingsPanel() {
    els.btnSettings.addEventListener('click', openSettings);
    els.btnSettingsClose.addEventListener('click', closeSettings);
    els.settingsOverlay.addEventListener('click', function (e) {
      if (e.target === els.settingsOverlay) closeSettings();
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !els.settingsOverlay.hidden) closeSettings();
    });

    els.settingAutoPlay.checked = SettingsManager.get('autoPlayReference');
    els.settingAutoPlay.addEventListener('change', function () {
      SettingsManager.set('autoPlayReference', els.settingAutoPlay.checked);
    });

    els.settingShowContour.checked = SettingsManager.get('showContour');
    els.settingShowContour.addEventListener('change', function () {
      SettingsManager.set('showContour', els.settingShowContour.checked);
      // Take effect immediately on the attempt already on screen, not just
      // the next recording -- turning it off should hide it right away,
      // and turning it on should reveal it if a trace has already been
      // scored (contourGraph.innerHTML is only ever populated when a
      // completed attempt exists, so an empty one here is never mistaken
      // for "should be showing").
      if (!els.settingShowContour.checked) {
        els.contourRow.hidden = true;
      } else if (els.contourGraph.innerHTML) {
        els.contourRow.hidden = false;
      }
    });

    els.settingParticleMode.checked = SettingsManager.get('particleMode');
    els.settingParticleMode.addEventListener('change', function () {
      SettingsManager.set('particleMode', els.settingParticleMode.checked);
      // Deliberately does NOT update the word already on screen -- takes
      // effect from the next word, same as level/autoPlayReference above
      // (see particleModeForWord's own comment for why keeping the "＋ が"
      // suffix and what gets scored in sync matters more here than for most
      // other settings).
    });

    syncLevelButtons();
    els.settingLevelButtons.forEach(function (btn) {
      btn.addEventListener('click', function () {
        SettingsManager.set('level', btn.dataset.value);
        syncLevelButtons();
        // Deliberately does NOT re-pick the current word -- the new level
        // applies from the next "Next word" on, matching how the auto-play
        // and pitch-curve settings above also only affect what happens
        // next rather than rewriting what's already on screen.
      });
    });

    els.installButton.addEventListener('click', function () {
      if (!deferredInstallPrompt) return;
      deferredInstallPrompt.prompt();
      deferredInstallPrompt.userChoice.then(function () {
        deferredInstallPrompt = null;
        renderInstallRow();
      });
    });

    window.addEventListener('beforeinstallprompt', function (e) {
      e.preventDefault();
      deferredInstallPrompt = e;
      renderInstallRow();
    });
    window.addEventListener('appinstalled', function () {
      deferredInstallPrompt = null;
      renderInstallRow();
    });
  }

  // ---- Boot ----

  // Distinct, accurate copy per PitchDetect.unsupportedReason() -- telling a
  // modern browser on an insecure origin to "try a recent browser" would be
  // wrong advice (switching browsers won't fix it) and would send the
  // learner on a pointless goose chase, so this must not collapse to one
  // generic message.
  var UNSUPPORTED_MESSAGES = {
    'insecure-context':
      'マイク録音には安全な接続が必要です。\n' +
      'Microphone recording requires a secure context. You’re viewing this page over an insecure connection (' +
      (typeof location !== 'undefined' ? location.protocol + '//' + location.host : '') +
      '). Use http://localhost (not an IP address or LAN hostname) when serving locally, or HTTPS when deployed.',
    'no-media-devices':
      'お使いのブラウザはマイク録音に対応していません。\n' +
      'This browser doesn’t support microphone recording, so onchou’s practice feature can’t run here. Try a recent Chrome, Firefox, Edge, or Safari.',
    'no-audio-context':
      'お使いのブラウザは音声解析に対応していません。\n' +
      'This browser doesn’t support the Web Audio API, so onchou can’t analyze your pitch. Try a recent Chrome, Firefox, Edge, or Safari.',
  };

  function boot() {
    // Independent of mic/Web Audio support -- the settings dialog (install
    // prompt, auto-play toggle) works the same whether or not the quiz UI
    // below is available.
    setupSettingsPanel();

    var reason = PitchDetect.unsupportedReason();
    if (reason) {
      els.unsupportedNoticeText.textContent = UNSUPPORTED_MESSAGES[reason] || UNSUPPORTED_MESSAGES['no-media-devices'];
      els.unsupportedNotice.hidden = false;
      els.quiz.hidden = true;
      return;
    }

    els.quiz.hidden = false;
    els.recordBtn.disabled = true;
    setupReferenceAudio();
    setupRecording();
    setupPlayback();

    fetch('data/words.json')
      .then(function (res) { return res.json(); })
      .then(function (data) {
        // A response that parses as JSON but isn't a non-empty array (an
        // empty `[]`, or a malformed shape) isn't caught by the .catch()
        // below, which only covers network/parse failures -- without this,
        // pickNextWord() would quietly return null forever, Record would
        // stay enabled with no word loaded, and the first attempt would
        // throw inside handleTrace() (moraCountFor(null)) with no
        // user-visible message at all.
        words = Array.isArray(data) ? data : [];
        if (!words.length) {
          els.detectMessage.hidden = false;
          els.detectMessage.textContent = 'Could not load word data.';
          return;
        }
        nextWord();
        els.recordBtn.disabled = false;
      })
      .catch(function () {
        els.wordText.textContent = '';
        els.detectMessage.hidden = false;
        els.detectMessage.textContent = 'Could not load word data.';
      });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
