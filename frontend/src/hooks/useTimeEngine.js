import { useCallback, useState, useEffect, useRef } from 'react';

const UPDATE_INTERVAL_MS = 100;
const MAX_FRAME_GAP_MS = 1000;

export function useTimeEngine({ nowMode = false } = {}) {
  const nowModeRef = useRef(nowMode);
  nowModeRef.current = nowMode;
  const [simDate, updateSimDate] = useState(() => new Date());
  // Скорость = симулированных СЕКУНД за реальную секунду. Раньше множитель
  // означал «дней за секунду», из-за чего ×1 был суточным ускорением, а
  // реального времени в приложении не существовало вовсе.
  const [timeMultiplier, setTimeMultiplier] = useState(1);
  const [isPaused, setIsPaused] = useState(false);
  const clockRef = useRef(null);
  const setSimDate = useCallback(update => {
    clockRef.current?.seek(typeof update === 'function');
    // A seek must commit even if its updater returns the existing Date.
    updateSimDate(previous => new Date(typeof update === 'function' ? update(previous) : update));
  }, []);

  useEffect(() => {
    let raf = null;
    let lastTime = performance.now();
    let elapsedSinceUpdate = 0;
    let pendingSimulationMs = 0;
    let paused = isPaused;
    let multiplier = timeMultiplier;
    let hidden = document.hidden;
    let seeking = false;

    const flush = () => {
      // Capture the delta before resetting it: React may defer the updater.
      const delta = pendingSimulationMs;
      pendingSimulationMs = 0;
      elapsedSinceUpdate = 0;
      if (delta !== 0) {
        const wallDate = nowModeRef.current && multiplier === 1 ? new Date() : null;
        updateSimDate(prev => wallDate ?? new Date(prev.getTime() + delta));
      }
    };

    const advance = now => {
      if (seeking) return;
      const elapsed = now - lastTime;
      lastTime = now;
      // Ignore suspended frames, but retain the full elapsed time of normal frames.
      if (paused || hidden || elapsed < 0 || elapsed > MAX_FRAME_GAP_MS) return;
      // elapsed — миллисекунды реального времени, multiplier — сколько
      // симулированных секунд проходит за одну реальную, поэтому итог
      // сразу в миллисекундах без пересчёта на сутки.
      pendingSimulationMs += elapsed * multiplier;
      elapsedSinceUpdate += elapsed;
      if (elapsedSinceUpdate >= UPDATE_INTERVAL_MS) flush();
    };

    const tick = now => {
      raf = null;
      advance(now);
      schedule();
    };

    const schedule = () => {
      if (raf !== null) cancelAnimationFrame(raf);
      raf = !paused && !hidden ? requestAnimationFrame(tick) : null;
    };

    clockRef.current = {
      commit(nextPaused, nextMultiplier) {
        if (paused !== nextPaused || multiplier !== nextMultiplier) {
          const now = performance.now();
          // A pause or rate change in the seek's commit starts at the new
          // date. Elapsed time after the seek cannot use the previous rate.
          if (seeking) lastTime = now;
          else {
            advance(now);
            flush();
          }
          paused = nextPaused;
          multiplier = nextMultiplier;
          schedule();
        }
        seeking = false;
      },
      seek(relative) {
        if (relative) {
          advance(performance.now());
          flush();
        } else {
          lastTime = performance.now();
          pendingSimulationMs = 0;
          elapsedSinceUpdate = 0;
        }
        seeking = true;
      },
    };

    const onVisibilityChange = () => {
      advance(performance.now());
      flush();
      hidden = document.hidden;
      schedule();
    };

    document.addEventListener('visibilitychange', onVisibilityChange);
    schedule();

    return () => {
      if (raf !== null) cancelAnimationFrame(raf);
      document.removeEventListener('visibilitychange', onVisibilityChange);
      clockRef.current = null;
    };
  }, []);

  useEffect(() => {
    clockRef.current?.commit(isPaused, timeMultiplier);
  }, [simDate, isPaused, timeMultiplier]);

  return { simDate, setSimDate, timeMultiplier, setTimeMultiplier, isPaused, setIsPaused };
}
