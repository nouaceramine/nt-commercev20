// صفحة الكشك الذاتي داخل المحل — عائلات الأصناف أولاً → المنتج المطلوب → الإضافات / بدون (بلا حساب)
import { useState, useEffect, useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { Button } from '../components/ui/button';
import { Badge } from '../components/ui/badge';
import { ShoppingCart, Plus, Minus, Trash2, CheckCircle2, Loader2, Store, Timer, ArrowRight, Layers, Search, XCircle } from 'lucide-react';

const fmt = (n) => new Intl.NumberFormat('fr-DZ', { maximumFractionDigits: 2 }).format(n || 0);
const TAG_AR = { gluten: 'غلوتين', nuts: 'مكسرات', dairy: 'ألبان', egg: 'بيض', fish: 'سمك', sesame: 'سمسم', spicy: 'حار', vegan: 'نباتي صرف', vegetarian: 'نباتي' };
const TAG_EN = { gluten: 'Gluten', nuts: 'Nuts', dairy: 'Dairy', egg: 'Egg', fish: 'Fish', sesame: 'Sesame', spicy: 'Spicy', vegan: 'Vegan', vegetarian: 'Vegetarian' };
const GRP_AR = { 'Suppléments': 'الإضافات', 'Extras': 'الإضافات' };
const RESET_SECONDS = 20;

const sigOf = (id, mods, removed) =>
  `${id}|${(mods || []).map(m => m.option).join('+')}|${(removed || []).map(r => (r.product_id || r.name)).sort().join('+')}`;

export default function KioskPage() {
  const { tenantId } = useParams();
  const [menu, setMenu] = useState(null);
  const [error, setError] = useState(null);
  const [cart, setCart] = useState([]); // {sig,id,name,name_en,price,qty,mods,removed}
  const [modFor, setModFor] = useState(null);
  const [modSel, setModSel] = useState({});
  const [remSel, setRemSel] = useState([]);
  const [dlgQty, setDlgQty] = useState(1);
  const [modErr, setModErr] = useState('');
  const [selFamKey, setSelFamKey] = useState(null);
  const [query, setQuery] = useState('');
  const [sending, setSending] = useState(false);
  const [done, setDone] = useState(null);
  const [ordState, setOrdState] = useState(null); // p673: waiting | approved | cancelled
  const [countdown, setCountdown] = useState(0);
  const [name, setName] = useState('');
  const [phone, setPhone] = useState('');
  const [showCart, setShowCart] = useState(false);
  const [lang, setLang] = useState(() => { try { return localStorage.getItem('pub_lang') || 'ar'; } catch (_e) { return 'ar'; } });
  const isAr = lang !== 'en';
  const setL = (l) => { setLang(l); try { localStorage.setItem('pub_lang', l); } catch (_e) {} };
  const dname = (x) => (!isAr && x && x.name_en) ? x.name_en : (x ? x.name : '');
  const STR = isAr ? {
    askStaff: 'اسأل الموظف عن طريقة الطلب', gotIt: 'استلمنا طلبك!',
    prepaidDone: 'ادفع عند الكاشير ثم يجهز طلبك', inKitchen: 'طلبك الآن في المطبخ',
    yourNo: 'رقم طلبك', total: 'المجموع', cur: 'دج', newIn: 'طلب جديد خلال', sec: 'ث',
    newNow: 'طلب جديد الآن', selfOrder: 'اطلب بنفسك', menu: 'القائمة', cart: 'السلة',
    addCart: 'أضف للسلة', yourCart: 'سلتك', namePh: 'اسمك (اختياري — لناديك عند الجاهزية)',
    phoneReq: 'رقم هاتفك (إجباري)', phoneOpt: 'رقم هاتفك (اختياري)',
    submitPre: 'أرسل الطلب وادفع عند الكاشير', submitPost: 'أرسل الطلب للمطبخ',
    chooseFamily: 'اختر القسم أو العائلة للبدء', allFamilies: 'كل العائلات', backFamilies: 'رجوع للعائلات',
    searchPh: 'ابحث عن صنف…', without: 'بدون (حذف مكوّنات)', withoutLbl: 'بدون',
    chooseFrom: 'يرجى الاختيار من: ', itemsUnit: 'صنف', qtyLbl: 'الكمية',
  } : {
    askStaff: 'Ask a staff member how to order', gotIt: 'Order received!',
    prepaidDone: 'Pay at the cashier, then your order is prepared', inKitchen: 'Your order is now in the kitchen',
    yourNo: 'Your order number', total: 'Total', cur: 'DA', newIn: 'New order in', sec: 's',
    newNow: 'New order now', selfOrder: 'Self-ordering', menu: 'Menu', cart: 'Cart',
    addCart: 'Add to cart', yourCart: 'Your cart', namePh: 'Your name (optional — to call you when ready)',
    phoneReq: 'Your phone number (required)', phoneOpt: 'Your phone number (optional)',
    submitPre: 'Send order & pay at cashier', submitPost: 'Send order to kitchen',
    chooseFamily: 'Choose a category to start', allFamilies: 'All categories', backFamilies: 'Back to categories',
    searchPh: 'Search items…', without: 'Without (remove ingredients)', withoutLbl: 'No',
    chooseFrom: 'Please choose from: ', itemsUnit: 'items', qtyLbl: 'Quantity',
  };
  const TAG_L = isAr ? TAG_AR : TAG_EN;
  const langBtn = (
    <button onClick={() => setL(isAr ? 'en' : 'ar')} className="border rounded-full px-3 py-1.5 text-xs font-bold shrink-0 bg-background" data-testid="lang-toggle">{isAr ? 'EN' : 'عربي'}</button>
  );

  useEffect(() => {
    fetch(`/api/restaurant/public/kiosk/${tenantId}`)
      .then(async (r) => {
        if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail === 'غير موجود' ? 'الكشك غير مفعّل حالياً' : 'تعذر تحميل القائمة');
        return r.json();
      })
      .then(setMenu)
      .catch((e) => setError(e.message));
  }, [tenantId]);

  // p673: متابعة حالة موافقة الكاشير على طلب الكشك كل 3 ثوانٍ حتى تظهر النتيجة للزبون
  useEffect(() => {
    if (!done?.id) { setOrdState(null); return; }
    if (!done.needs_approval) { setOrdState('approved'); return; }
    let alive = true;
    setOrdState('waiting');
    const tick = async () => {
      try {
        const r = await fetch(`/api/restaurant/public/kiosk/${tenantId}/status/${done.id}`, { cache: 'no-store' });
        if (!r.ok) return;
        const d = await r.json();
        if (!alive) return;
        if (d.status === 'cancelled') setOrdState('cancelled');
        else if (!d.needs_approval) setOrdState('approved');
        else setOrdState('waiting');
      } catch (_e) {}
    };
    tick();
    const iv = setInterval(tick, 3000);
    return () => { alive = false; clearInterval(iv); };
  }, [done, tenantId]);

  useEffect(() => {
    if (!done) return;
    setCountdown(RESET_SECONDS);
    const iv = setInterval(() => setCountdown((c) => {
      if (ordState === 'waiting') return c; // لا تُصفّر الشاشة أثناء انتظار قرار الكاشير
      if (c <= 1) { clearInterval(iv); resetAll(); return 0; }
      return c - 1;
    }), 1000);
    return () => clearInterval(iv);
  }, [done, ordState]); // eslint-disable-line react-hooks/exhaustive-deps

  const resetAll = () => { setDone(null); setOrdState(null); setCart([]); setName(''); setPhone(''); setShowCart(false); setSelFamKey(null); setQuery(''); };

  const families = useMemo(() => {
    const m = new Map();
    (menu?.items || []).forEach((it) => {
      const k = it.family_id || `name:${it.family || STR.menu}`;
      if (!m.has(k)) m.set(k, { key: k, label: it.family || STR.menu, items: [], image: '' });
      const e = m.get(k);
      e.items.push(it);
      if (!e.image && it.image_url) e.image = it.image_url;
    });
    return Array.from(m.values()).sort((a, b) => a.label.localeCompare(b.label, isAr ? 'ar' : 'en'));
  }, [menu, STR.menu, isAr]);

  const selFam = useMemo(() => families.find(f => f.key === selFamKey) || null, [families, selFamKey]);
  const famItems = useMemo(() => {
    const list = selFam ? selFam.items : [];
    if (!query.trim()) return list;
    const q = query.trim().toLowerCase();
    return list.filter(it => (it.name || '').toLowerCase().includes(q) || (it.name_en || '').toLowerCase().includes(q));
  }, [selFam, query]);

  const openItem = (it) => {
    if ((it.modifier_groups || []).length || (it.removable_ingredients || []).length) {
      setModFor(it); setModSel({}); setRemSel([]); setDlgQty(1); setModErr('');
    } else {
      addPlain(it);
    }
  };

  const addPlain = (it) => {
    const s = sigOf(it.id, [], []);
    setCart((prev) => {
      const ex = prev.find((c) => c.sig === s);
      if (ex) return prev.map((c) => (c === ex ? { ...c, qty: c.qty + 1 } : c));
      return [...prev, { sig: s, id: it.id, name: it.name, name_en: it.name_en || '', price: it.price, qty: 1, mods: [], removed: [] }];
    });
  };

  const addWithMods = () => {
    const groups = modFor?.modifier_groups || [];
    for (const g of groups) {
      if (g.required && !(modSel[g.name] || []).length) {
        setModErr(STR.chooseFrom + ((isAr ? (GRP_AR[g.name] || g.name) : g.name)));
        return;
      }
    }
    const mods = [];
    let delta = 0;
    for (const g of groups) {
      for (const opName of (modSel[g.name] || [])) {
        const op = (g.options || []).find((o) => o.name === opName);
        if (op) { mods.push({ group: g.name, option: op.name, price_delta: Number(op.price_delta) || 0 }); delta += Number(op.price_delta) || 0; }
      }
    }
    const removed = (modFor.removable_ingredients || [])
      .filter((r) => remSel.includes(r.product_id || r.name))
      .map(r => ({ product_id: r.product_id || null, name: r.name_ar || r.name }));
    const s = sigOf(modFor.id, mods, removed);
    setCart((prev) => {
      const ex = prev.find((c) => c.sig === s);
      if (ex) return prev.map((c) => (c === ex ? { ...c, qty: c.qty + dlgQty } : c));
      return [...prev, { sig: s, id: modFor.id, name: modFor.name, name_en: modFor.name_en || '', price: modFor.price + delta, qty: dlgQty, mods, removed }];
    });
    setModFor(null); setModSel({}); setRemSel([]); setDlgQty(1); setModErr('');
  };

  const setQty = (idx, q) => setCart((prev) => q <= 0 ? prev.filter((_, i) => i !== idx) : prev.map((c, i) => (i === idx ? { ...c, qty: q } : c)));
  const total = cart.reduce((s, c) => s + c.price * c.qty, 0);
  const cartCount = cart.reduce((s, c) => s + c.qty, 0);

  const submit = async () => {
    if (!cart.length || sending) return;
    if (menu?.require_phone && !phone.trim()) return;
    setSending(true);
    try {
      const r = await fetch(`/api/restaurant/public/kiosk/${tenantId}/order`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          items: cart.map((c) => ({
            product_id: c.id,
            quantity: c.qty,
            modifiers: c.mods.length ? c.mods : null,
            removed_ingredients: c.removed.length ? c.removed.map(x => ({ product_id: x.product_id, name: x.name })) : null,
          })),
          customer_name: name.trim() || undefined,
          customer_phone: phone.trim() || undefined,
        }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail === 'انتظر قليلاً قبل إرسال طلب آخر' ? d.detail : (d.detail || 'تعذر إرسال الطلب'));
      setDone(d);
    } catch (e) {
      alert(e.message);
    } finally {
      setSending(false);
    }
  };

  if (error) {
    return (
      <div dir={isAr ? 'rtl' : 'ltr'} className="min-h-screen flex items-center justify-center bg-background p-6">
        <div className="text-center space-y-3" data-testid="kiosk-error">
          <Store className="h-14 w-14 mx-auto text-muted-foreground" />
          <p className="text-xl font-bold">{error}</p>
          <p className="text-sm text-muted-foreground">{STR.askStaff}</p>
        </div>
      </div>
    );
  }

  if (!menu) {
    return (
      <div dir={isAr ? 'rtl' : 'ltr'} className="min-h-screen flex items-center justify-center bg-background">
        <Loader2 className="h-10 w-10 animate-spin text-primary" data-testid="kiosk-loading" />
      </div>
    );
  }

  if (done) {
    return (
      <div dir={isAr ? 'rtl' : 'ltr'} className="min-h-screen flex flex-col items-center justify-center bg-background p-6 gap-5">
        {ordState === 'cancelled'
          ? <XCircle className="h-20 w-20 text-red-500" />
          : ordState === 'waiting'
            ? <Timer className="h-20 w-20 text-amber-500 animate-pulse" />
            : <CheckCircle2 className="h-20 w-20 text-green-600" />}
        <p className="text-2xl font-bold" data-testid="kiosk-done-title">
          {ordState === 'cancelled' ? (isAr ? 'أُلغي الطلب' : 'Commande annulée') : ordState === 'waiting' ? (isAr ? 'استلمنا طلبك' : 'Commande reçue') : STR.gotIt}
        </p>
        <p className="text-muted-foreground">{menu.payment_mode === 'prepaid' ? STR.prepaidDone : STR.inKitchen}</p>
        {ordState === 'waiting' && (
          <div className="rounded-2xl border-2 border-amber-300 bg-amber-50 text-amber-900 px-5 py-3 text-center max-w-md space-y-1" data-testid="kiosk-wait-approval">
            <p className="font-black text-base">{isAr ? 'طلبك بانتظار موافقة الصندوق (POS)' : 'En attente de validation par la caisse'}</p>
            <p className="text-xs">{isAr ? 'سيبدأ المطبخ بتحضير طلبك فور موافقة الكاشير — ابقَ قرب الشاشة لرؤية التأكيد.' : 'Le cuisinier commencera après validation de la caisse.'}</p>
          </div>
        )}
        {ordState === 'approved' && (
          <div className="rounded-2xl border-2 border-emerald-300 bg-emerald-50 text-emerald-800 px-5 py-2.5 text-center max-w-md" data-testid="kiosk-approved-ok">
            <p className="font-black text-base">{isAr ? 'وافق الصندوق على طلبك — جارٍ التحضير الآن' : 'Commande validée — en préparation'}</p>
          </div>
        )}
        {ordState === 'cancelled' && (
          <div className="rounded-2xl border-2 border-red-300 bg-red-50 text-red-800 px-5 py-3 text-center max-w-md" data-testid="kiosk-cancelled-info">
            <p className="font-black text-base">{isAr ? 'تم إلغاء هذا الطلب من قِبل الصندوق — يرجى مراجعة الكاشير' : 'Commande refusée — voir la caisse'}</p>
          </div>
        )}
        <div className="border-4 border-primary rounded-3xl px-10 py-6 text-center">
          <p className="text-sm text-muted-foreground mb-1">{STR.yourNo}</p>
          <p className="text-4xl font-black tracking-wider" dir="ltr" data-testid="kiosk-done-code">{done.code}</p>
        </div>
        <p className="text-lg font-semibold">{STR.total}: {fmt(done.final_total ?? done.total)} {STR.cur}</p>
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Timer className="h-4 w-4" />
          <span data-testid="kiosk-countdown">{STR.newIn} {countdown} {STR.sec}</span>
        </div>
        <Button size="lg" className="min-h-[56px] px-10 text-lg" onClick={resetAll} data-testid="kiosk-new-order">{STR.newNow}</Button>
        {langBtn}
      </div>
    );
  }

  return (
    <div dir={isAr ? 'rtl' : 'ltr'} className="min-h-screen bg-background pb-28" data-testid="kiosk-page">
      <header className="sticky top-0 z-10 bg-background/95 backdrop-blur border-b px-4 py-3 flex items-center justify-between">
        <div>
          <h1 className="text-xl font-black">{menu.restaurant_name}</h1>
          <p className="text-xs text-muted-foreground">{menu.counter_name} — {STR.selfOrder}</p>
        </div>
        <div className="flex items-center gap-2">
          {langBtn}
          <Badge variant="secondary" className="text-sm px-3 py-1" data-testid="kiosk-counter-badge">{menu.counter_name}</Badge>
        </div>
      </header>

      <main className="max-w-6xl mx-auto p-4 space-y-6">
        {!selFam ? (
          <section data-testid="kiosk-families" className="space-y-4">
            <div className="text-center py-2">
              <h2 className="text-2xl font-black">{STR.chooseFamily}</h2>
              <p className="text-sm text-muted-foreground mt-1">{families.length} {isAr ? 'عائلة متاحة' : 'categories'}</p>
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-4">
              {families.map((f, idx) => (
                <button key={f.key} type="button" onClick={() => { setSelFamKey(f.key); setQuery(''); }}
                  className="group border rounded-3xl overflow-hidden text-right bg-card hover:border-primary hover:shadow-lg active:scale-95 transition-all"
                  data-testid={`kiosk-family-${idx}`} data-family-name={f.label}>
                  <div className="h-32 sm:h-40 bg-muted/40 overflow-hidden flex items-center justify-center">
                    {f.image ? (
                      <img src={f.image} alt={f.label} className="w-full h-full object-cover group-hover:scale-105 transition-transform" loading="lazy" />
                    ) : (
                      <Layers className="h-12 w-12 text-muted-foreground/50" />
                    )}
                  </div>
                  <div className="p-4">
                    <p className="font-black text-lg leading-snug">{f.label}</p>
                    <p className="text-xs text-muted-foreground mt-1">{f.items.length} {STR.itemsUnit}</p>
                  </div>
                </button>
              ))}
            </div>
          </section>
        ) : (
          <section data-testid="kiosk-family-items" className="space-y-4">
            <div className="flex items-center justify-between gap-3 flex-wrap sticky top-[69px] bg-background/95 backdrop-blur py-2 z-[5]">
              <Button variant="outline" size="lg" onClick={() => { setSelFamKey(null); setQuery(''); }} data-testid="kiosk-back-families" className="rounded-2xl">
                <ArrowRight className={`h-5 w-5 ${isAr ? 'ml-1' : 'mr-1 rotate-180'}`} /> {STR.backFamilies}
              </Button>
              <h2 className="text-xl font-black flex-1 text-center">{selFam.label}</h2>
              <div className="relative">
                <Search className="h-4 w-4 absolute top-1/2 -translate-y-1/2 start-3 text-muted-foreground" />
                <input value={query} onChange={e => setQuery(e.target.value)} placeholder={STR.searchPh}
                  className="border rounded-2xl ps-9 pe-3 h-11 text-sm bg-background w-44" data-testid="kiosk-search" />
              </div>
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-4">
              {famItems.map((it) => (
                <button key={it.id} type="button" onClick={() => openItem(it)}
                  className="border rounded-2xl overflow-hidden text-right hover:border-primary active:scale-95 transition-all bg-card flex flex-col justify-between"
                  data-testid={`kiosk-item-${it.name}`} data-testid-item={it.id}>
                  <div className="h-32 bg-muted/30 overflow-hidden flex items-center justify-center">
                    {it.image_url ? <img src={it.image_url} alt={dname(it)} className="w-full h-full object-cover" loading="lazy" /> : <Layers className="h-10 w-10 text-muted-foreground/40" />}
                  </div>
                  <div className="p-3 flex-1 flex flex-col justify-between">
                    <div>
                      <span className="font-bold text-base leading-snug block">{dname(it)}</span>
                      {(it.dietary_tags || []).length > 0 && (
                        <span className="flex flex-wrap gap-1 mt-1">
                          {(it.dietary_tags || []).map(tg => <span key={tg} className="text-[10px] border rounded-full px-1.5 py-0.5 text-muted-foreground" data-testid="kiosk-tag">{TAG_L[tg] || tg}</span>)}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center justify-between mt-2">
                      <span className="text-primary font-black text-lg">{fmt(it.price)} {STR.cur}</span>
                      {((it.modifier_groups || []).length || (it.removable_ingredients || []).length) > 0 && (
                        <span className="text-[10px] bg-primary/10 text-primary font-bold px-2 py-0.5 rounded-full">{isAr ? 'خيارات' : 'Options'}</span>
                      )}
                    </div>
                  </div>
                </button>
              ))}
            </div>
            {famItems.length === 0 && <p className="text-center text-muted-foreground py-10">—</p>}
          </section>
        )}
      </main>

      {cart.length > 0 && !showCart && (
        <div className="fixed bottom-0 inset-x-0 p-4 bg-gradient-to-t from-background via-background z-20">
          <Button size="lg" className="w-full max-w-2xl mx-auto flex min-h-[60px] text-lg font-bold rounded-2xl" onClick={() => setShowCart(true)} data-testid="kiosk-open-cart">
            <ShoppingCart className="h-5 w-5 ml-2" />
            {STR.cart} ({cartCount}) — {fmt(total)} {STR.cur}
          </Button>
        </div>
      )}

      {/* نافذة الإضافات وبدون */}
      {modFor && (
        <div className="fixed inset-0 z-30 bg-black/50 flex items-end sm:items-center justify-center p-0 sm:p-4" onClick={() => setModFor(null)}>
          <div className="bg-background rounded-t-3xl sm:rounded-3xl w-full sm:max-w-lg p-5 space-y-4 max-h-[88vh] overflow-y-auto" onClick={(e) => e.stopPropagation()} data-testid="kiosk-mods">
            <div className="flex items-center gap-3">
              {modFor.image_url && <img src={modFor.image_url} alt="" className="h-16 w-16 rounded-2xl object-cover" />}
              <div>
                <h3 className="text-lg font-bold">{dname(modFor)}</h3>
                <p className="text-primary font-black">{fmt(modFor.price)} {STR.cur}</p>
              </div>
            </div>
            {(modFor.modifier_groups || []).map((g) => (
              <div key={g.name}>
                <p className="font-semibold mb-2">{(isAr ? (GRP_AR[g.name] || g.name) : g.name)}{g.required ? ' *' : ''}</p>
                <div className="flex flex-wrap gap-2">
                  {(g.options || []).map((op) => {
                    const sel = (modSel[g.name] || []).includes(op.name);
                    return (
                      <button key={op.name} type="button"
                        onClick={() => {
                          setModErr('');
                          setModSel((prev) => {
                            const cur = prev[g.name] || [];
                            const next = sel ? cur.filter((x) => x !== op.name) : (g.max_select === 1 ? [op.name] : [...cur, op.name]);
                            return { ...prev, [g.name]: next };
                          });
                        }}
                        className={`border rounded-full px-4 py-2 text-sm font-medium min-h-[44px] ${sel ? 'bg-primary text-primary-foreground border-primary' : ''}`}
                        data-testid={`kiosk-mod-${op.name}`}>
                        {op.name}{Number(op.price_delta) ? ` (+${fmt(op.price_delta)})` : ''}
                      </button>
                    );
                  })}
                </div>
              </div>
            ))}
            {(modFor.removable_ingredients || []).length > 0 && (
              <div data-testid="kiosk-without-group">
                <p className="font-semibold mb-2 text-red-600">{STR.without}</p>
                <div className="flex flex-wrap gap-2">
                  {(modFor.removable_ingredients || []).map((r) => {
                    const rk = r.product_id || r.name;
                    const sel = remSel.includes(rk);
                    return (
                      <button key={rk} type="button"
                        onClick={() => setRemSel(prev => prev.includes(rk) ? prev.filter(x => x !== rk) : [...prev, rk])}
                        className={`border rounded-full px-4 py-2 text-sm font-medium min-h-[44px] ${sel ? 'bg-red-600 text-white border-red-600' : ''}`}
                        data-testid={`kiosk-without-${r.product_id}`}>
                        {STR.withoutLbl} {isAr ? (r.name_ar || r.name) : (r.name_en || r.name)}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
            <div className="flex items-center justify-between border rounded-2xl p-2">
              <span className="font-semibold text-sm">{STR.qtyLbl}</span>
              <div className="flex items-center gap-3">
                <Button size="icon" variant="outline" className="h-10 w-10" onClick={() => setDlgQty(q => Math.max(1, q - 1))} data-testid="kiosk-dlg-minus"><Minus className="h-4 w-4" /></Button>
                <span className="font-black text-lg w-6 text-center">{dlgQty}</span>
                <Button size="icon" variant="outline" className="h-10 w-10" onClick={() => setDlgQty(q => Math.min(20, q + 1))} data-testid="kiosk-dlg-plus"><Plus className="h-4 w-4" /></Button>
              </div>
            </div>
            {modErr && <p className="text-sm font-bold text-red-600" data-testid="kiosk-mod-err">{modErr}</p>}
            <Button size="lg" className="w-full min-h-[56px] text-lg" onClick={addWithMods} data-testid="kiosk-mods-add">{STR.addCart}</Button>
          </div>
        </div>
      )}

      {/* نافذة السلة */}
      {showCart && (
        <div className="fixed inset-0 z-30 bg-black/50 flex items-end sm:items-center justify-center p-0 sm:p-4" onClick={() => setShowCart(false)}>
          <div className="bg-background rounded-t-3xl sm:rounded-3xl w-full sm:max-w-md p-5 space-y-4 max-h-[90vh] overflow-y-auto" onClick={(e) => e.stopPropagation()} data-testid="kiosk-cart">
            <h3 className="text-lg font-bold">{STR.yourCart}</h3>
            {cart.map((c, i) => (
              <div key={c.sig} className="flex items-center justify-between gap-2 border rounded-xl p-3">
                <div className="min-w-0">
                  <p className="font-semibold truncate">{dname(c)}</p>
                  {c.mods.length > 0 && <p className="text-xs text-emerald-700 truncate">{c.mods.map((m) => m.option).join('، ')}</p>}
                  {(c.removed || []).length > 0 && <p className="text-xs text-red-600 truncate" data-testid="kiosk-cart-rem">{STR.withoutLbl}: {c.removed.map(x => x.name).join('، ')}</p>}
                  <p className="text-sm text-primary font-bold">{fmt(c.price * c.qty)} {STR.cur}</p>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <Button size="icon" variant="outline" className="h-11 w-11" onClick={() => setQty(i, c.qty - 1)} data-testid="kiosk-qty-minus">
                    {c.qty === 1 ? <Trash2 className="h-4 w-4" /> : <Minus className="h-4 w-4" />}
                  </Button>
                  <span className="w-8 text-center font-bold">{c.qty}</span>
                  <Button size="icon" variant="outline" className="h-11 w-11" onClick={() => setQty(i, c.qty + 1)} data-testid="kiosk-qty-plus">
                    <Plus className="h-4 w-4" />
                  </Button>
                </div>
              </div>
            ))}
            <div className="space-y-2">
              <input value={name} onChange={(e) => setName(e.target.value)} placeholder={STR.namePh}
                className="w-full border rounded-xl px-4 min-h-[52px] text-base bg-background" data-testid="kiosk-name" />
              <input value={phone} onChange={(e) => setPhone(e.target.value)} placeholder={menu.require_phone ? STR.phoneReq : STR.phoneOpt}
                inputMode="tel" dir="ltr" className="w-full border rounded-xl px-4 min-h-[52px] text-base bg-background text-right" data-testid="kiosk-phone" />
            </div>
            <div className="flex items-center justify-between text-lg font-black border-t pt-3">
              <span>{STR.total}</span><span data-testid="kiosk-total">{fmt(total)} {STR.cur}</span>
            </div>
            <Button size="lg" className="w-full min-h-[60px] text-lg font-bold"
              disabled={sending || (menu.require_phone && !phone.trim())}
              onClick={submit} data-testid="kiosk-submit">
              {sending ? <Loader2 className="h-5 w-5 animate-spin" /> : (menu.payment_mode === 'prepaid' ? STR.submitPre : STR.submitPost)}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
