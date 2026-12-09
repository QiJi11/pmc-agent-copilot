import { useEffect, useState } from 'react';

function readProfile() {
  if (typeof window === 'undefined' || !window.matchMedia) {
    return { isMobile: false, isCoarsePointer: false, isDesktop: true };
  }
  const narrow = window.matchMedia('(max-width: 767px)').matches;
  const coarse = window.matchMedia('(pointer: coarse)').matches;
  const desktop = window.matchMedia('(min-width: 1024px)').matches;
  return {
    isMobile: narrow,
    isCoarsePointer: coarse,
    isDesktop: desktop,
  };
}

/** 根据 CSS 媒体能力（视口断点与粗指针触控特征）识别手机端与桌面端，避免脆弱 UA 嗅探。 */
export default function useViewportProfile() {
  const [profile, setProfile] = useState(readProfile);

  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return undefined;
    const mqNarrow = window.matchMedia('(max-width: 767px)');
    const mqCoarse = window.matchMedia('(pointer: coarse)');
    const mqDesktop = window.matchMedia('(min-width: 1024px)');

    const sync = () => {
      const next = {
        isMobile: mqNarrow.matches,
        isCoarsePointer: mqCoarse.matches,
        isDesktop: mqDesktop.matches,
      };
      setProfile(next);
      document.documentElement.classList.toggle('pmc-is-mobile', next.isMobile);
      document.documentElement.classList.toggle('pmc-coarse-pointer', next.isCoarsePointer);
    };

    sync();
    mqNarrow.addEventListener?.('change', sync);
    mqCoarse.addEventListener?.('change', sync);
    mqDesktop.addEventListener?.('change', sync);
    return () => {
      mqNarrow.removeEventListener?.('change', sync);
      mqCoarse.removeEventListener?.('change', sync);
      mqDesktop.removeEventListener?.('change', sync);
    };
  }, []);

  return profile;
}
