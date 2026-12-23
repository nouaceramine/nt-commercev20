// p320+p321: شاشة تلفاز المنتجات — توفر حي مربوط بالمخزون/الوصفات، تحديث كل 10 ث
// الوضع الافتراضي: شبكة بطاقات. ?mode=slider : شرائح صور بملء الشاشة تدور كل 8 ث
import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';
import { ChefHat, Ban, WifiOff } from 'lucide-react';

// p563: حركة مستمرة + فيديو خفي — تمنع شاشات العرض (webOS) من الدخول في وضع السكون
const KB_CSS = `@keyframes tvKenBurns{0%{transform:scale(1) translate(0,0)}100%{transform:scale(1.22) translate(-3.5%,-3%)}}
.tv-kb{animation:tvKenBurns 10s ease-in-out infinite alternate;will-change:transform}
.tv-kb-alt{animation-duration:14s;animation-delay:-5s}
@keyframes tvSheen{0%{background-position:200% 0}100%{background-position:-200% 0}}
.tv-banner{background-size:200% 100%;animation:tvSheen 6s linear infinite}
@keyframes tvPulse{0%,100%{transform:scale(1)}50%{transform:scale(1.08)}}
.tv-pulse{animation:tvPulse 2.4s ease-in-out infinite;display:inline-block}`;
const KEEPALIVE_SRC = "/api/static/uploads/dishes/keepalive.mp4";
// p588c: منع انطفاء الشاشة بثلاث طبقات — Wake Lock API + فيديو حي يُعاد تشغيله فور توقفه + كشف التجميد وإعادة التحميل
const KeepAlive = () => {
  const vidRef = useRef(null);
  useEffect(() => {
    let lock = null, dead = false;
    const acquire = async () => {
      try { if (!dead && navigator.wakeLock) lock = await navigator.wakeLock.request('screen'); } catch (_e) { /* غير مدعوم */ }
    };
    acquire();
    const onVis = () => { if (document.visibilityState === 'visible') acquire(); };
    document.addEventListener('visibilitychange', onVis);
    const v = vidRef.current;
    const kick = () => { if (v && v.paused) v.play().catch(() => {}); };
    ['pause', 'stalled', 'ended', 'error', 'suspend'].forEach(ev => v && v.addEventListener(ev, kick));
    const iv = setInterval(() => { kick(); if (!lock) acquire(); }, 20000);
    // لو علّق webOS الصفحة أكثر من 60 ث (سكون/تجميد) — أعد تحميل المنيو فور الاستيقاظ
    let last = Date.now();
    const wd = setInterval(() => {
      const now = Date.now();
      if (now - last > 60000) { location.reload(); return; }
      last = now;
    }, 5000);
    return () => {
      dead = true;
      document.removeEventListener('visibilitychange', onVis);
      clearInterval(iv); clearInterval(wd);
      try { lock && lock.release(); } catch (_e) {}
    };
  }, []);
  return (
    <>
      <style>{KB_CSS}</style>
      <video ref={vidRef} autoPlay muted loop playsInline aria-hidden="true"
        style={{ position: 'fixed', bottom: 0, right: 0, width: 96, height: 54, opacity: 0.01, pointerEvents: 'none' }}>
        <source src={KEEPALIVE_SRC} type="video/mp4" />
      </video>
    </>
  );
};

export default function TvMenuPage({ tenantIdProp, forceSlider, menuFamilies, menuFamiliesLeft } = {}) {  // p322: props; p552: فلتر عائلات; p562: عمود أيسر اختياري
  const { tenantId: paramTenantId } = useParams();
  const tenantId = tenantIdProp || paramTenantId;
  const [searchParams] = useSearchParams();
  const sliderMode = forceSlider || searchParams.get('mode') === 'slider';
  // p602: لغة المنيو — ?lang= ثم لغة الجهاز، والافتراضي فرنسية (شاشة الزبائن)
  const lang = searchParams.get('lang') || (typeof localStorage !== 'undefined' ? localStorage.getItem('language') : null) || 'fr';
  const isAr = lang === 'ar';
  const dn = (p) => ((isAr ? (p?.name_ar || p?.name) : (p?.name || p?.name_ar)) || '');
  const [data, setData] = useState(null);
  const [err, setErr] = useState(false);
  const [clock, setClock] = useState(new Date());
  const [slideIdx, setSlideIdx] = useState(0);

  const fetchMenu = useCallback(async () => {
    try {
      const r = await fetch(`/api/restaurant/public/menu-board/${tenantId}`);
      if (!r.ok) { setErr(true); return; }
      setData(await r.json());
      setErr(false);
    } catch { setErr(true); }
  }, [tenantId]);

  useEffect(() => {
    fetchMenu();
    const t = setInterval(fetchMenu, 10000);
    const c = setInterval(() => setClock(new Date()), 1000);
    return () => { clearInterval(t); clearInterval(c); };
  }, [fetchMenu]);

  const twoCol = !!(menuFamiliesLeft && menuFamiliesLeft.length);  // p562
  const items = useMemo(() => {
    const all = data?.items || [];
    // p552: فلترة حسب عائلات الشاشة (العمود الأيمن عند التقسيم) — فارغ = كل العائلات
    const right = (menuFamilies && menuFamilies.length)
      ? all.filter(p => new Set(menuFamilies).has(p.family || ''))
      : all;
    // p562: العمود الأيسر
    const left = twoCol ? all.filter(p => new Set(menuFamiliesLeft).has(p.family || '')) : [];
    return twoCol ? [...right, ...left] : right;
  }, [data, menuFamilies, menuFamiliesLeft, twoCol]);
  const itemsLeft = useMemo(() => {
    if (!twoCol) return [];
    const all = data?.items || [];
    return all.filter(p => new Set(menuFamiliesLeft).has(p.family || ''));
  }, [data, menuFamiliesLeft, twoCol]);

  // p559: تكبير تلقائي لملء شاشة التلفاز — يجرّب درجات تنازلية ويختار أكبر تكبير لا يتجاوز الشاشة
  const contentRef = useRef(null);
  const [fillScale, setFillScale] = useState(1);
  useEffect(() => {
    if (sliderMode) return;
    const el = contentRef.current;
    if (!el) return;
    let cancelled = false;
    const CANDS = [1.8, 1.6, 1.45, 1.3, 1.15, 1.0];
    const apply = (sc) => {
      el.style.transform = sc === 1 ? '' : `scale(${sc})`;
      el.style.transformOrigin = 'top right';
      el.style.width = sc === 1 ? '' : `${100 / sc}%`;
    };
    let i = 0;
    const tryNext = () => {
      if (cancelled) return;
      const sc = CANDS[i];
      apply(sc);
      requestAnimationFrame(() => {
        if (cancelled) return;
        const visualH = el.scrollHeight * sc;
        const viewH = window.innerHeight;
        if (visualH <= viewH * 0.98 || i === CANDS.length - 1) {
          setFillScale(sc);
          return;
        }
        i += 1;
        tryNext();
      });
    };
    const t = setTimeout(tryNext, 400);
    const onResize = () => { i = 0; tryNext(); };
    window.addEventListener('resize', onResize);
    return () => { cancelled = true; clearTimeout(t); window.removeEventListener('resize', onResize); };
  }, [sliderMode, items.length]);

  // p321: شرائح الصور — المنتجات المتوفرة ذات الصور فقط، صورة لكل عنصر من المعرض
  const slides = useMemo(() => {
    const out = [];
    for (const p of items) {
      if (!p.available) continue;
      const imgs = (p.images && p.images.length ? p.images : (p.image_url ? [p.image_url] : [])).filter(Boolean);
      for (const src of imgs) out.push({ src, name: dn(p), price: p.price, family: p.family, remaining: p.remaining });  // p602
    }
    return out;
  }, [items]);

  // p548: تجميع حسب العائلة + دمج الأحجام (L/XL/MEGA) في بطاقة واحدة لسهولة القراءة
  const SIZE_RE = /\s+(?:حجم\s*(MEGA|XL|L)|(قطعة|بلاطو|نصف|غير ربع|كامل|كويس|صدر)|(MEGA|XL|L|Part|Plateau|½|¾|entier|entière|grand))$/; // p590: \s+ إلزامية حتى لا تلتهم «1L» الخاصة بالمشروبات + كلمات الأحجام الفرنسية
  const SIZE_ORDER = { 'كويس': -2, 'صدر': -1, 'قطعة': 0, 'Part': 0, 'نصف': 0, '½': 0, 'L': 1, 'غير ربع': 1, '¾': 1, 'XL': 2, 'كامل': 2, 'entier': 2, 'entière': 2, 'grand': 2, 'MEGA': 3, 'بلاطو': 4, 'Plateau': 4 };
  const famArMap = useMemo(() => { const m = {}; for (const p of items) if (p.family && !m[p.family]) m[p.family] = p.family_ar || ''; return m; }, [items]);  // p602
  const buildFamilies = (list) => {
    const famOrder = [];
    const famMap = new Map();
    for (const p of list) {
      const fam = p.family || '';
      if (!famMap.has(fam)) { famMap.set(fam, new Map()); famOrder.push(fam); }
      const groups = famMap.get(fam);
      const m = dn(p).match(SIZE_RE);  // p602
      const base = m ? dn(p).replace(SIZE_RE, '').trim() : dn(p);
      if (!groups.has(base)) groups.set(base, { key: base, name: base, image_url: p.image_url, sizes: [] });
      const g = groups.get(base);
      if (!g.image_url && p.image_url) g.image_url = p.image_url;
      g.sizes.push({ label: m ? (m[1] || m[2] || m[3]) : '', price: p.price, available: p.available, remaining: p.remaining });
    }
    return famOrder.map(f => [f, [...famMap.get(f).values()].map(g => ({
      ...g,
      sizes: g.sizes.sort((a, b) => (SIZE_ORDER[a.label] ?? 3) - (SIZE_ORDER[b.label] ?? 3)),
    }))]);
  };
  const families = useMemo(() => {
    const rightSet = twoCol ? items.filter(p => new Set(menuFamilies).has(p.family || '')) : items;
    return buildFamilies(rightSet);
  }, [items, twoCol, menuFamilies]);
  const familiesLeft = useMemo(() => buildFamilies(itemsLeft), [itemsLeft]);
  const availBases = new Set();
  for (const p of items) {
    if (!p.available) continue;
    const m = dn(p).match(SIZE_RE);  // p602
    availBases.add(m ? dn(p).replace(SIZE_RE, '').trim() : dn(p));
  }
  const soldOut = items.filter(i => {
    if (i.available) return false;
    const m = dn(i).match(SIZE_RE);  // p602
    const base = m ? dn(i).replace(SIZE_RE, '').trim() : dn(i);
    return !availBases.has(base);
  });


  useEffect(() => {
    if (!sliderMode || slides.length < 2) return;
    const t = setInterval(() => setSlideIdx(i => (i + 1) % slides.length), 8000);
    return () => clearInterval(t);
  }, [sliderMode, slides.length]);

  useEffect(() => { setSlideIdx(0); }, [slides.length]);

  // p563b: تحديث تلقائي كل 4 ساعات — يجلب أي نسخة جديدة ويحرر ذاكرة متصفح التلفاز
  useEffect(() => {
    const t = setTimeout(() => window.location.reload(), 4 * 3600 * 1000);
    return () => clearTimeout(t);
  }, []);

  // ---------- وضع الشرائح (إعلانات ملء الشاشة) ----------
  if (sliderMode && slides.length > 0 && !err) {
    const s = slides[slideIdx % slides.length];
    return (
      <div className="h-screen w-screen overflow-hidden bg-black relative" dir="rtl" data-testid="tvmenu-slider">
        <KeepAlive />
        {slides.map((sl, i) => (
          <img
            key={sl.src + i}
            src={sl.src}
            alt={sl.name}
            className={`absolute inset-0 w-full h-full object-cover transition-opacity duration-1000 tv-kb ${i % 2 ? 'tv-kb-alt' : ''} ${i === slideIdx % slides.length ? 'opacity-100' : 'opacity-0'}`}
          />
        ))}
        {/* تدرّج سفلي للقراءة */}
        <div className="absolute inset-x-0 bottom-0 h-2/5 bg-gradient-to-t from-black via-black/70 to-transparent" />
        {/* شريط علوي: اسم المطعم + ساعة */}
        <div className="absolute top-0 inset-x-0 flex items-center justify-between p-6 bg-gradient-to-b from-black/80 to-transparent">
          <div className="flex items-center gap-3">
            <ChefHat className="h-9 w-9 text-amber-400" />
            <span className="text-2xl font-bold text-white">{data?.restaurant_name || ''}</span>
          </div>
          <span className="text-2xl font-mono font-bold text-amber-400" dir="ltr">
            {clock.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' })}
          </span>
        </div>
        {/* معلومات الطبق */}
        <div className="absolute bottom-0 inset-x-0 p-10 flex items-end justify-between">
          <div>
            {s.family && <div className="text-amber-400 text-xl mb-2">{s.family}</div>}
            <h1 className="text-6xl font-black text-white drop-shadow-lg">{s.name}</h1>
            {s.remaining != null && s.remaining <= 10 && (
              <div className="mt-3 inline-block bg-amber-500 text-black text-xl font-bold rounded-xl px-4 py-1" data-testid="tvmenu-slide-low">بقي {s.remaining} فقط</div>
            )}
          </div>
          <div className="text-left">
            <div className="inline-block tv-pulse bg-amber-400 text-black text-6xl font-black rounded-3xl px-8 py-3 shadow-2xl">{s.price} <span className="text-3xl">دج</span></div>
          </div>
        </div>
        {/* مؤشر الشرائح */}
        {slides.length > 1 && (
          <div className="absolute bottom-4 inset-x-0 flex justify-center gap-2">
            {slides.map((_, i) => (
              <span key={i} className={`h-2 rounded-full transition-all ${i === slideIdx % slides.length ? 'w-8 bg-amber-400' : 'w-2 bg-white/40'}`} />
            ))}
          </div>
        )}
      </div>
    );
  }

  // ---------- الوضع الشبكي (افتراضي) ----------
  return (
    <div className="min-h-screen bg-black text-white p-5" dir="rtl" data-testid="tvmenu-page">
     <KeepAlive />
     <div ref={contentRef} style={fillScale !== 1 ? { transform: `scale(${fillScale})`, transformOrigin: 'top right', width: `${100 / fillScale}%` } : undefined}>
      {/* الترويسة */}
      <div className="flex items-center justify-between border-b border-neutral-800 pb-3 mb-5">
        <div className="flex items-center gap-4">
          <ChefHat className="h-9 w-9 text-amber-400" />
          <div>
            <h1 className="text-3xl font-black">{data?.restaurant_name || 'قائمة المنتجات'}</h1>
            <p className="text-neutral-400 text-sm mt-0.5">القائمة المتوفرة الآن — تُحدَّث لحظيًا</p>
          </div>
        </div>
        <div className="text-left" dir="ltr">
          <div className="text-3xl font-mono font-bold text-amber-400">
            {clock.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' })}
          </div>
          <div className="text-neutral-500 text-sm text-center">
            {clock.toLocaleDateString('ar-DZ', { weekday: 'long', day: 'numeric', month: 'long' })}
          </div>
        </div>
      </div>

      {err && (
        <div className="flex flex-col items-center justify-center py-32 text-neutral-500 gap-4">
          <WifiOff className="h-16 w-16" />
          <p className="text-2xl">الشاشة غير متاحة حاليًا</p>
        </div>
      )}

      {!err && items.length === 0 && (
        <p className="text-center text-neutral-500 text-2xl py-32">لا توجد منتجات معروضة بعد</p>
      )}

      {/* المتوفرة — مجمعة حسب العائلة، كل وجبة بأحجامها في بطاقة واحدة */}
      {(() => { const renderSections = (fams, dense) => fams.map(([fam, groups]) => {
        const visGroups = groups.filter(g => g.sizes.some(s => s.available));
        if (visGroups.length === 0) return null;
        return (
          <div key={fam || 'general'} className="mb-5">
            <div className="mb-3 mt-1" data-testid={`tvmenu-family-${fam}`}>
              <span className="inline-block tv-banner bg-gradient-to-l from-amber-400 via-orange-500 to-red-500 text-black text-3xl font-black rounded-xl px-8 py-2 shadow-md shadow-orange-950/60 tracking-wide">{(isAr && famArMap[fam]) || fam || (isAr ? 'أصناف عامة' : 'Divers')}</span>
            </div>
            <div className={dense ? "grid grid-cols-2 md:grid-cols-3 2xl:grid-cols-4 gap-3" : "grid grid-cols-3 md:grid-cols-5 xl:grid-cols-6 2xl:grid-cols-8 gap-3"}>
              {visGroups.map((g, gi) => (
                <div key={g.key} className="rounded-3xl bg-neutral-900 border-2 border-neutral-800 hover:border-amber-500/50 overflow-hidden shadow-xl shadow-black/60" data-testid={`tvmenu-card-${g.key}`}>
                  {g.image_url ? (
                    <img src={g.image_url} alt={g.name} className={`w-full h-28 object-cover tv-kb ${gi % 2 ? 'tv-kb-alt' : ''}`} />
                  ) : (
                    <div className="w-full h-28 bg-neutral-800 flex items-center justify-center">
                      <ChefHat className="h-10 w-10 text-neutral-700" />
                    </div>
                  )}
                  <div className="p-2.5 space-y-1.5">
                    <h3 className="text-xl font-bold leading-snug">{g.name}</h3>
                    {g.sizes.length === 1 && !g.sizes[0].label ? (
                      <div className="flex items-center justify-between">
                        <span className="inline-block tv-pulse bg-amber-400 text-black text-2xl font-black rounded-xl px-4 py-1 shadow-md">{g.sizes[0].price} <span className="text-sm font-bold">دج</span></span>
                        {g.sizes[0].remaining != null && g.sizes[0].remaining <= 10 && (
                          <span className="text-amber-400 text-base font-bold">بقي {g.sizes[0].remaining}</span>
                        )}
                      </div>
                    ) : (
                      <div className="space-y-1.5">
                        {g.sizes.map(sz => (
                          <div key={sz.label} className="flex items-center justify-between border-b border-neutral-800/60 pb-1 last:border-0">
                            <span className="text-lg font-extrabold text-neutral-300" dir="ltr">{sz.label}</span>
                            {sz.available ? (
                              <span className="inline-block bg-amber-400/95 text-black text-xl font-black rounded-lg px-3 py-0.5">{sz.price} <span className="text-xs font-bold">دج</span></span>
                            ) : (
                              <span className="bg-red-600/80 text-white text-xs font-bold rounded px-2 py-0.5">نفذ</span>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
        );
      });
      return twoCol ? (
        <div className="flex gap-8 items-start" data-testid="tvmenu-twocol">
          <div className="w-1/2">{renderSections(families, true)}</div>
          <div className="w-1/2">{renderSections(familiesLeft, true)}</div>
        </div>
      ) : renderSections(families, false);
      })()}

      {/* النافدة — تبقى ظاهرة كإشعار نفاد */}
      {soldOut.length > 0 && (
        <>
          <h2 className="text-2xl font-bold text-red-400 mt-12 mb-6 flex items-center gap-3">
            <Ban className="h-7 w-7" /> نفذت حاليًا
          </h2>
          <div className="grid grid-cols-3 md:grid-cols-5 xl:grid-cols-6 2xl:grid-cols-8 gap-3">
            {soldOut.map(p => (
              <div key={p.id} className="rounded-3xl bg-neutral-900/50 border border-red-900/40 overflow-hidden opacity-60" data-testid={`tvmenu-soldout-${p.id}`}>
                {p.image_url ? (
                  <img src={p.image_url} alt={p.name} className="w-full h-28 object-cover grayscale" />
                ) : (
                  <div className="w-full h-28 bg-neutral-800/50 flex items-center justify-center grayscale">
                    <ChefHat className="h-16 w-16 text-neutral-700" />
                  </div>
                )}
                <div className="p-2.5 space-y-1">
                  <h2 className="text-lg font-bold text-neutral-400 leading-snug">{dn(p)}</h2>
                  <div className="flex items-center justify-between">
                    <span className="text-xl font-bold text-neutral-500 line-through">{p.price} دج</span>
                    <span className="bg-red-600 text-white text-xs font-bold rounded-lg px-2 py-0.5">نفذت الكمية</span>
                  </div>
                </div>
              </div>
            ))}
          </div>
        </>
      )}
     </div>
    </div>
  );
}
