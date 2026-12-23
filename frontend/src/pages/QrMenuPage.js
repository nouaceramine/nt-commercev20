// p311: صفحة طلب QR العمومية — الزبون يمسح رمز الطاولة ويطلب دون تسجيل دخول
// p647: إعادة تصميم راقية للهاتف — عائلات ومنتجات بالصور + «بدون» + تناسق ألوان دافئ
import { useState, useEffect, useMemo, useRef } from 'react';
import { useParams, useNavigate } from 'react-router-dom';  // p325: navigate لاستبدال المسح بالرابط المؤقت
import { Button } from '../components/ui/button';
import { Badge as _Badge } from '../components/ui/badge';
import { ShoppingCart, Plus, Minus, Trash2, CheckCircle2, Loader2, Share2, Check, Instagram, Facebook, Music2, MapPin, MessageCircle, Globe, UtensilsCrossed } from 'lucide-react';  // p334

const fmt = (n) => new Intl.NumberFormat('fr-DZ', { maximumFractionDigits: 2 }).format(n || 0);
const TAG_AR = { gluten: 'غلوتين', nuts: 'مكسرات', dairy: 'ألبان', egg: 'بيض', fish: 'سمك', sesame: 'سمسم', spicy: 'حار', vegan: 'نباتي صرف', vegetarian: 'نباتي' };  // p365
const TAG_EN = { gluten: 'Gluten', nuts: 'Nuts', dairy: 'Dairy', egg: 'Egg', fish: 'Fish', sesame: 'Sesame', spicy: 'Spicy', vegan: 'Vegan', vegetarian: 'Vegetarian' };  // p368
const GRP_AR = { 'Suppléments': 'إضافات' };  // p647: ترجمة أسماء مجموعات الإضافات

// p647: صورة المنتج أو بديل متدرج أنيق
const DishImg = ({ src, alt, cls, iconCls }) => (
  src
    ? <img src={src} alt={alt || ''} className={cls} loading="lazy" />
    : <div className={`${cls} bg-gradient-to-br from-amber-100 to-orange-100 flex items-center justify-center`}><UtensilsCrossed className={`${iconCls || 'h-6 w-6'} text-amber-400`} /></div>
);

export default function QrMenuPage() {
  const { tenantId, tableId, token } = useParams();
  const navigate = useNavigate();  // p325  // p323: token = الرابط المؤقت للطاولة
  const [menu, setMenu] = useState(null);
  const [error, setError] = useState(null);
  const [cart, setCart] = useState([]); // {sig,id,name,name_en,price,qty,mods:[],removed:[]}
  const [modFor, setModFor] = useState(null);
  const [modSel, setModSel] = useState({});
  const [remSel, setRemSel] = useState([]);  // p647: «بدون» المختارة في الحوار
  const [dlgQty, setDlgQty] = useState(1);   // p647
  const [sending, setSending] = useState(false);
  const [done, setDone] = useState(null);
  const [phone, setPhone] = useState('');  // p315: اختياري — إشعار واتساب عند الجاهزية
  const [showCart, setShowCart] = useState(false);
  const [copied, setCopied] = useState(false);  // p334
  const [activeFam, setActiveFam] = useState('');  // p647
  const secRefs = useRef({});  // p647: تمرير لقسم العائلة
  // p368: مفتاح اللغة عربي/إنجليزي — يُحفظ محلياً ويشمل أسماء الأطباق (name_en) والنصوص
  const [lang, setLang] = useState(() => { try { return localStorage.getItem('pub_lang') || 'ar'; } catch (_e) { return 'ar'; } });
  const isAr = lang !== 'en';
  const setL = (l) => { setLang(l); try { localStorage.setItem('pub_lang', l); } catch (_e) {} };
  const dname = (x) => (!isAr && x && x.name_en) ? x.name_en : (x ? x.name : '');
  const rname = (r) => isAr ? (r.name_ar || r.name || '') : (r.name_en || r.name || r.name_ar || '');  // p647
  const gname = (g) => isAr ? (GRP_AR[g.name] || g.name) : g.name;  // p647
  const STR = isAr ? {
    subtitle: 'اطلب مباشرة من طاولتك', menu: 'القائمة', items: 'عنصر', cur: 'دج',
    addCart: 'إضافة للسلة', yourOrder: 'طلبك', total: 'المجموع', payAtCashier: 'الدفع عند الكاشير',
    phonePh: 'رقم الهاتف (اختياري) — لإشعارك عند الجاهزية', submit: 'إرسال الطلب للمطبخ',
    gotIt: 'استلمنا طلبك!', orderNo: 'رقم الطلب', newOrder: 'طلب جديد',
    prepaidMsg: 'سجّلنا طلبك — أكّد الدفع عند الكاشير وسيبدأ التحضير فورًا',
    postpaidMsg: 'سيصلك طلبك إلى طاولتك قريبًا',
    without: 'بدون…', qty: 'الكمية', table: 'طاولة',
  } : {
    subtitle: 'Order directly from your table', menu: 'Menu', items: 'items', cur: 'DA',
    addCart: 'Add to cart', yourOrder: 'Your order', total: 'Total', payAtCashier: 'Pay at the cashier',
    phonePh: 'Phone number (optional) — to notify you when ready', submit: 'Send order to kitchen',
    gotIt: 'Order received!', orderNo: 'Order number', newOrder: 'New order',
    prepaidMsg: 'Order registered — confirm payment at the cashier and preparation starts immediately',
    postpaidMsg: 'Your order will arrive at your table shortly',
    without: 'Without…', qty: 'Quantity', table: 'Table',
  };
  const TAG_L = isAr ? TAG_AR : TAG_EN;

  useEffect(() => {
    const EXPIRED = 'انتهت صلاحية رابط الطلب — امسح رمز الطاولة من جديد';
    if (!token) {
      // p325: المسح من الرمز المطبوع الدائم — نسترجع رابط الطلب المؤقت الحالي ونستبدل العنوان به
      fetch(`/api/restaurant/public/table-session/${tenantId}/${tableId}`)
        .then(async (r) => {
          if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || 'رمز الطاولة غير صالح');
          return r.json();
        })
        .then((d) => navigate(`/r/${tenantId}/${tableId}/${d.token}`, { replace: true }))
        .catch((e) => setError(e.message));
      return;
    }
    fetch(`/api/restaurant/public/table-menu/${tenantId}/${tableId}/${token}`)
      .then(async (r) => {
        if (!r.ok) {
          const d = (await r.json().catch(() => ({}))).detail || '';
          if (r.status === 410 || r.status === 404 || d === 'Not Found') throw new Error(EXPIRED);
          throw new Error(d || 'تعذر تحميل القائمة');
        }
        return r.json();
      })
      .then(setMenu)
      .catch((e) => setError(e.message));
  }, [tenantId, tableId, token, navigate]);  // p323

  // p647: العائلات مرتبة مع أول صورة متاحة كغلاف
  const famList = useMemo(() => {
    const out = [];
    const seen = {};
    (menu?.items || []).forEach((it) => {
      const fam = it.family || STR.menu;
      if (!seen[fam]) { seen[fam] = { name: fam, img: it.image_url || '', items: [] }; out.push(seen[fam]); }
      if (!seen[fam].img && it.image_url) seen[fam].img = it.image_url;
      seen[fam].items.push(it);
    });
    return out;
  }, [menu, STR.menu]);  // p368: إعادة التجميع عند تبديل اللغة (اسم العائلة الاحتياطي)

  const sig = (id, mods, removed) =>
    id + '|' + (mods || []).map(m => m.option).join('+') + '|' + (removed || []).map(r => r.product_id || r.name).sort().join('+');  // p647

  const addPlain = (it) => {
    const s = sig(it.id, [], []);
    setCart((prev) => {
      const ex = prev.find((c) => c.sig === s);
      if (ex) return prev.map((c) => (c === ex ? { ...c, qty: c.qty + 1 } : c));
      return [...prev, { sig: s, id: it.id, name: it.name, name_en: it.name_en || '', price: it.price, qty: 1, mods: [], removed: [] }];
    });
  };

  const openDlg = (it) => { setModFor(it); setModSel({}); setRemSel([]); setDlgQty(1); };  // p647

  const addWithMods = () => {
    const groups = modFor?.modifier_groups || [];
    for (const g of groups) {
      if (g.required && !(modSel[g.name] || []).length) return;
    }
    const mods = [];
    let delta = 0;
    for (const g of groups) {
      for (const opName of (modSel[g.name] || [])) {
        const op = (g.options || []).find((o) => o.name === opName);
        if (op) { mods.push({ group: g.name, option: op.name }); delta += Number(op.price_delta) || 0; }
      }
    }
    const removed = (modFor.removable_ingredients || []).filter((r) => remSel.includes(r.product_id || r.name));  // p647
    const s = sig(modFor.id, mods, removed);
    setCart((prev) => {
      const ex = prev.find((c) => c.sig === s);
      if (ex) return prev.map((c) => (c === ex ? { ...c, qty: c.qty + dlgQty } : c));
      return [...prev, { sig: s, id: modFor.id, name: modFor.name, name_en: modFor.name_en || '', price: modFor.price + delta, qty: dlgQty, mods, removed }];
    });
    setModFor(null); setModSel({}); setRemSel([]); setDlgQty(1);
  };

  const setQty = (idx, q) => setCart((prev) => q <= 0 ? prev.filter((_, i) => i !== idx) : prev.map((c, i) => (i === idx ? { ...c, qty: q } : c)));
  const total = cart.reduce((s, c) => s + c.price * c.qty, 0);
  // p334: مشاركة رابط الطاولة الدائم عبر Web Share API (ونسخ احتياطي)
  const shareTable = async () => {
    const url = `${window.location.origin}/r/${tenantId}/${tableId}`;
    const text = `اطلب معي من ${(menu?.restaurant_name) || 'المطعم'} — ${(menu?.table_name) || 'طاولتنا'}`;
    if (navigator.share) {
      try { await navigator.share({ title: (menu?.restaurant_name) || 'قائمة الطعام', text, url }); return; } catch (_e) { /* أُلغيت المشاركة */ }
    }
    try { await navigator.clipboard.writeText(url); setCopied(true); setTimeout(() => setCopied(false), 2500); } catch (_e) {}
  };

  const SOCIAL_META = [  // p334
    { key: 'instagram', Icon: Instagram, label: 'إنستغرام' },
    { key: 'facebook', Icon: Facebook, label: 'فيسبوك' },
    { key: 'tiktok', Icon: Music2, label: 'تيك توك' },
    { key: 'google_maps', Icon: MapPin, label: 'قيّمنا على خرائط جوجل' },
    { key: 'whatsapp', Icon: MessageCircle, label: 'واتساب' },
    { key: 'website', Icon: Globe, label: 'موقعنا' },
  ];
  const socialLinks = SOCIAL_META.filter(m => ((menu?.social) || {})[m.key]);
  const socialCard = socialLinks.length > 0 && (
    <div className="bg-white border border-stone-200 rounded-2xl p-4 space-y-3 w-full max-w-sm mx-auto shadow-sm" data-testid="qr-social">
      <p className="font-bold text-sm text-center text-stone-700">تابعنا وقيّمنا — دعمك يساعدنا على النمو</p>
      <div className="flex flex-wrap justify-center gap-2">
        {socialLinks.map(({ key, Icon, label }) => (
          <a key={key} href={menu.social[key]} target="_blank" rel="noopener noreferrer"
             className="flex items-center gap-1.5 border border-stone-200 rounded-full px-3 py-1.5 text-sm font-medium text-stone-700 hover:bg-amber-50"
             data-testid={`qr-social-${key}`}>
            <Icon className="h-4 w-4" />{label}
          </a>
        ))}
      </div>
    </div>
  );
  const shareBtn = (
    <Button variant="outline" onClick={shareTable} className="min-h-[44px] border-stone-300 text-stone-700" data-testid="qr-share-table">
      {copied ? <Check className="h-4 w-4 ml-1" /> : <Share2 className="h-4 w-4 ml-1" />}
      {copied ? 'نُسخ رابط الطاولة — أرسله لصديقك' : 'شارك الطاولة مع أصدقائك'}
    </Button>
  );


  const submit = async () => {
    if (!cart.length || sending) return;
    setSending(true);
    try {
      const r = await fetch(`/api/restaurant/public/order/${tenantId}/${tableId}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          items: cart.map((c) => ({
            product_id: c.id,
            quantity: c.qty,
            modifiers: c.mods.length ? c.mods : null,
            removed_ingredients: c.removed.length ? c.removed.map((x) => ({ product_id: x.product_id, name: x.name_ar || x.name })) : null,  // p647
          })),
          customer_phone: phone.trim() || null,  // p315
          token: token || null,  // p323
        }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || 'فشل إرسال الطلب');
      setDone({ code: d.code || 'تم', prepaid: d.status === 'pending_payment' });  // p336: نمط الدفع المسبق يغيّر الرسالة
      setCart([]);
    } catch (e) {
      setError(e.message);
    } finally { setSending(false); }
  };

  if (error) return (
    <div className="min-h-screen flex items-center justify-center p-6 text-center bg-[#FBF7F1]" dir={isAr ? 'rtl' : 'ltr'} data-testid="qr-error">
      <p className="text-lg text-stone-500">{error}</p>
    </div>
  );
  if (done) return (
    <div className="min-h-screen flex flex-col items-center justify-center gap-3 p-6 text-center bg-[#FBF7F1]" dir={isAr ? 'rtl' : 'ltr'} data-testid="qr-success">
      <CheckCircle2 className="h-16 w-16 text-emerald-600" />
      <h1 className="text-2xl font-black text-stone-900">{STR.gotIt}</h1>
      <p className="text-stone-500">{STR.orderNo}: <span className="font-mono font-bold">{done.code}</span></p>
      <p className="text-sm text-stone-500">
        {done.prepaid ? STR.prepaidMsg : STR.postpaidMsg}
      </p>
      <Button onClick={() => setDone(null)} className="bg-amber-700 hover:bg-amber-800" data-testid="qr-new-order">{STR.newOrder}</Button>
      {/* p334: مشاركة الطاولة + سوشيال المطعم بعد نجاح الطلب */}
      {shareBtn}
      <p className="text-xs text-stone-400 max-w-xs">شارك رابط الطاولة مع من معك — كل الطلبات تجتمع تلقائيًا على نفس الطاولة</p>
      {socialCard}
    </div>
  );
  if (!menu) return (
    <div className="min-h-screen flex items-center justify-center bg-[#FBF7F1]" dir={isAr ? 'rtl' : 'ltr'}><Loader2 className="h-8 w-8 animate-spin text-amber-700" /></div>
  );

  const dlgDelta = modFor ? (modFor.modifier_groups || []).reduce((s, g) => s + (modSel[g.name] || []).reduce((s2, opn) => { const op = (g.options || []).find((o) => o.name === opn); return s2 + (Number(op?.price_delta) || 0); }, 0), 0) : 0;

  return (
    <div className="min-h-screen bg-[#FBF7F1] pb-28" dir={isAr ? 'rtl' : 'ltr'} data-testid="qr-menu-page">
      {/* p647: ترويسة دافئة */}
      <header className="sticky top-0 z-10 bg-[#FBF7F1]/95 backdrop-blur border-b border-stone-200 px-4 py-3 flex items-center justify-between gap-2">
        <div className="min-w-0">
          <h1 className="text-xl font-black text-stone-900 truncate">{menu.restaurant_name || STR.menu}</h1>
          <p className="text-xs text-stone-500">{STR.subtitle}{menu.table_name ? ` · ${STR.table} ${menu.table_name}` : ''}</p>
        </div>
        <button onClick={() => setL(isAr ? 'en' : 'ar')} className="border border-stone-300 bg-white rounded-full px-3 py-1.5 text-xs font-bold shrink-0 text-stone-700" data-testid="lang-toggle">{isAr ? 'EN' : 'عربي'}</button>
      </header>

      {/* p647: شريط العائلات بالصور — ثابت وقابل للتمرير */}
      <nav className="sticky top-[60px] z-10 bg-[#FBF7F1]/95 backdrop-blur border-b border-stone-200 px-3 py-2 flex gap-3 overflow-x-auto" data-testid="qr-fam-bar">
        {famList.map((f) => (
          <button key={f.name} data-testid={`qr-fam-${f.name}`}
            onClick={() => { setActiveFam(f.name); secRefs.current[f.name]?.scrollIntoView({ behavior: 'smooth', block: 'start' }); }}
            className={`flex flex-col items-center gap-1 shrink-0 w-16 ${activeFam === f.name ? '' : 'opacity-80'}`}>
            <DishImg src={f.img} alt={f.name}
              cls={`h-14 w-14 rounded-full object-cover border-2 ${activeFam === f.name ? 'border-amber-600 ring-2 ring-amber-300' : 'border-white shadow'}`}
              iconCls="h-5 w-5" />
            <span className={`text-[11px] font-bold leading-tight text-center line-clamp-2 ${activeFam === f.name ? 'text-amber-800' : 'text-stone-600'}`}>{f.name}</span>
          </button>
        ))}
      </nav>

      <main className="px-3 pt-3 space-y-6 max-w-xl mx-auto">
        {famList.map((f) => (
          <section key={f.name} ref={(el) => { secRefs.current[f.name] = el; }} className="scroll-mt-32" data-testid={`qr-famsec-${f.name}`}>
            {/* p647: غلاف العائلة بالصورة */}
            <div className="relative h-24 rounded-2xl overflow-hidden mb-3 shadow-sm">
              <DishImg src={f.img} alt={f.name} cls="absolute inset-0 h-full w-full object-cover" iconCls="h-8 w-8" />
              <div className="absolute inset-0 bg-gradient-to-t from-black/70 via-black/25 to-transparent" />
              <h2 className="absolute bottom-2 right-3 text-white font-black text-lg drop-shadow">{f.name}</h2>
              <span className="absolute bottom-2.5 left-3 text-white/90 text-xs font-bold bg-black/40 rounded-full px-2 py-0.5">{f.items.length}</span>
            </div>
            <div className="grid grid-cols-1 gap-2.5">
              {f.items.map((it) => (
                <div key={it.id} className="flex items-center gap-3 bg-white border border-stone-200/70 rounded-2xl p-2.5 shadow-sm active:scale-[0.99] transition-transform cursor-pointer"
                  onClick={() => openDlg(it)}
                  data-testid={`qr-item-${it.id}`}>
                  <DishImg src={it.image_url} alt={dname(it)} cls="h-20 w-20 rounded-xl object-cover shrink-0 border border-stone-100" />
                  <div className="flex-1 min-w-0">
                    <p className="font-bold text-stone-900 leading-snug">{dname(it)}</p>
                    {(it.dietary_tags || []).length > 0 && (
                      <span className="flex flex-wrap gap-1 mt-0.5">
                        {(it.dietary_tags || []).map(tg => <span key={tg} className="text-[10px] border border-stone-200 rounded-full px-1.5 py-0.5 text-stone-500" data-testid="qr-tag">{TAG_L[tg] || tg}</span>)}
                      </span>
                    )}
                    <p className="text-amber-800 font-black mt-0.5">{fmt(it.price)} {STR.cur}</p>
                  </div>
                  <button className="h-11 w-11 rounded-full bg-amber-700 text-white flex items-center justify-center shrink-0 shadow active:scale-90 transition-transform"
                    data-testid={`qr-add-${it.id}`}
                    onClick={(e) => { e.stopPropagation(); ((it.modifier_groups || []).length || (it.removable_ingredients || []).length) ? openDlg(it) : addPlain(it); }}>
                    <Plus className="h-5 w-5" />
                  </button>
                </div>
              ))}
            </div>
          </section>
        ))}
      </main>

      {/* p334: شريط المشاركة والسوشيال أسفل القائمة */}
      <section className="p-4 space-y-3 flex flex-col items-center max-w-xl mx-auto">
        {shareBtn}
        {socialCard}
      </section>

      {cart.length > 0 && (
        <button onClick={() => setShowCart(true)}
          className="fixed bottom-4 inset-x-4 z-20 max-w-xl mx-auto bg-amber-700 text-white rounded-2xl p-4 flex items-center justify-between shadow-xl shadow-amber-900/20"
          data-testid="qr-cart-bar">
          <span className="flex items-center gap-2 font-bold"><ShoppingCart className="h-5 w-5" /> {cart.reduce((s, c) => s + c.qty, 0)} {STR.items}</span>
          <span className="font-black text-lg">{fmt(total)} {STR.cur}</span>
        </button>
      )}

      {/* p647: حوار الصنف — صورة كبيرة + إضافات + «بدون» + كمية */}
      {modFor && (
        <div className="fixed inset-0 z-30 bg-black/50 flex items-end" onClick={() => setModFor(null)}>
          <div className="bg-white w-full max-w-xl mx-auto rounded-t-3xl p-4 space-y-4 max-h-[85vh] overflow-y-auto" onClick={(e) => e.stopPropagation()} data-testid="qr-mod-dialog">
            <DishImg src={modFor.image_url} alt={dname(modFor)} cls="h-40 w-full rounded-2xl object-cover border border-stone-100" iconCls="h-10 w-10" />
            <div className="flex items-center justify-between">
              <h3 className="font-black text-lg text-stone-900">{dname(modFor)}</h3>
              <p className="text-amber-800 font-black">{fmt(modFor.price)} {STR.cur}</p>
            </div>
            {(modFor.modifier_groups || []).map((g) => (
              <div key={g.name}>
                <p className="font-bold text-sm mb-1.5 text-stone-800">{gname(g)}{g.required ? ' *' : ''}</p>
                <div className="flex flex-wrap gap-2">
                  {(g.options || []).map((op) => {
                    const sel = (modSel[g.name] || []).includes(op.name);
                    return (
                      <button key={op.name}
                        className={`min-h-[44px] rounded-full px-4 text-sm font-bold border transition-colors ${sel ? 'bg-amber-700 text-white border-amber-700' : 'bg-white text-stone-700 border-stone-300'}`}
                        data-testid={`qr-mod-${op.name}`}
                        onClick={() => setModSel((prev) => {
                          const cur = prev[g.name] || [];
                          const next = cur.includes(op.name) ? cur.filter((x) => x !== op.name)
                            : (g.max_select === 1 ? [op.name] : [...cur, op.name]);
                          return { ...prev, [g.name]: next };
                        })}>
                        {op.name}{op.price_delta ? ` (+${fmt(op.price_delta)})` : ''}
                      </button>
                    );
                  })}
                </div>
              </div>
            ))}
            {(modFor.removable_ingredients || []).length > 0 && (
              <div>
                <p className="font-bold text-sm mb-1.5 text-stone-800">{STR.without}</p>
                <div className="flex flex-wrap gap-2">
                  {modFor.removable_ingredients.map((r) => {
                    const key = r.product_id || r.name;
                    const sel = remSel.includes(key);
                    return (
                      <button key={key}
                        className={`min-h-[40px] rounded-full px-4 text-sm font-bold border transition-colors ${sel ? 'bg-red-600 text-white border-red-600 line-through' : 'bg-white text-stone-600 border-stone-300'}`}
                        data-testid={`qr-rem-${r.name}`}
                        onClick={() => setRemSel((prev) => sel ? prev.filter((x) => x !== key) : [...prev, key])}>
                        {rname(r)}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-2">
                <span className="text-sm font-bold text-stone-600">{STR.qty}</span>
                <button className="h-10 w-10 rounded-full border border-stone-300 flex items-center justify-center active:scale-90" onClick={() => setDlgQty((q) => Math.max(1, q - 1))} data-testid="qr-dlg-minus"><Minus className="h-4 w-4" /></button>
                <span className="w-8 text-center font-black text-lg">{dlgQty}</span>
                <button className="h-10 w-10 rounded-full border border-stone-300 flex items-center justify-center active:scale-90" onClick={() => setDlgQty((q) => Math.min(20, q + 1))} data-testid="qr-dlg-plus"><Plus className="h-4 w-4" /></button>
              </div>
            </div>
            <Button className="w-full min-h-[50px] text-base font-black bg-amber-700 hover:bg-amber-800 rounded-xl" onClick={addWithMods} data-testid="qr-mod-confirm">
              {STR.addCart} · {fmt((modFor.price + dlgDelta) * dlgQty)} {STR.cur}
            </Button>
          </div>
        </div>
      )}

      {showCart && (
        <div className="fixed inset-0 z-30 bg-black/50 flex items-end" onClick={() => setShowCart(false)}>
          <div className="bg-white w-full max-w-xl mx-auto rounded-t-3xl p-4 space-y-3 max-h-[80vh] overflow-y-auto" onClick={(e) => e.stopPropagation()} data-testid="qr-cart-sheet">
            <h3 className="font-black text-lg text-stone-900">{STR.yourOrder}</h3>
            {cart.map((c, i) => (
              <div key={c.sig} className="flex items-center gap-2 border-b border-stone-100 pb-2">
                <div className="flex-1 min-w-0">
                  <p className="font-bold text-sm text-stone-900">{dname(c)}</p>
                  {c.mods.length > 0 && <p className="text-xs text-stone-500">{c.mods.map((m) => m.option).join(' + ')}</p>}
                  {c.removed.length > 0 && <p className="text-xs text-red-600 font-bold">{isAr ? 'بدون: ' : 'Sans: '}{c.removed.map((x) => rname(x)).join('، ')}</p>}
                  <p className="text-amber-800 text-sm font-black">{fmt(c.price * c.qty)} {STR.cur}</p>
                </div>
                <div className="flex items-center gap-1">
                  <Button size="sm" variant="outline" className="h-9 w-9 p-0 border-stone-300" onClick={() => setQty(i, c.qty - 1)} data-testid={`qr-minus-${i}`}>{c.qty === 1 ? <Trash2 className="h-4 w-4" /> : <Minus className="h-4 w-4" />}</Button>
                  <span className="w-6 text-center font-black">{c.qty}</span>
                  <Button size="sm" variant="outline" className="h-9 w-9 p-0 border-stone-300" onClick={() => setQty(i, c.qty + 1)} data-testid={`qr-plus-${i}`}><Plus className="h-4 w-4" /></Button>
                </div>
              </div>
            ))}
            <div className="flex justify-between font-black text-lg pt-1 text-stone-900"><span>{STR.total}</span><span>{fmt(total)} {STR.cur}</span></div>
            <p className="text-xs text-stone-400 text-center">{STR.payAtCashier}</p>
            <input
              type="tel" value={phone} onChange={(e) => setPhone(e.target.value)}
              placeholder={STR.phonePh}
              className="w-full border border-stone-300 rounded-xl p-3 text-sm bg-white"
              data-testid="qr-phone-input"
            />
            <Button className="w-full min-h-[50px] text-lg font-black bg-amber-700 hover:bg-amber-800 rounded-xl" onClick={submit} disabled={sending} data-testid="qr-submit-btn">
              {sending ? <Loader2 className="h-5 w-5 animate-spin" /> : STR.submit}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
