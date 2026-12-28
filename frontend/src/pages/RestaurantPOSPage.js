// p339: نقطة بيع مخصصة للمطاعم — وضع طاولات / وضع سريع، شبكة مصورة بأهداف لمس كبيرة، الأكثر مبيعًا أولًا
import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { useNavigate } from 'react-router-dom';  // p625
import apiClient from '../lib/apiClient';
import { localDateKey, periodBounds } from '../lib/periodRanges';
import { errText } from '../lib/errorText';
import { useLanguage } from '../contexts/LanguageContext';
import { Layout } from '../components/Layout';
import { Button } from '../components/ui/button';
import { Badge } from '../components/ui/badge';
import { Input } from '../components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../components/ui/select';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '../components/ui/dialog';
import { UtensilsCrossed, Plus, Minus, Send, Trash2, RefreshCw, Search, Banknote, Zap, Percent, ReceiptText, Flame, Wallet, TrendingUp, TrendingDown, Scale, Pencil, Truck, Monitor, Eraser, ShoppingCart, Users, ListPlus, SlidersHorizontal, Ban, ClipboardList, Clock, BarChart3, ArrowLeftRight, ShoppingBag, Printer, History } from 'lucide-react';  // p625+p633+p643
import { toast } from 'sonner';
import { startRealtime, onEvent, stopRealtime } from '../lib/realtime';

const fmt = (n) => new Intl.NumberFormat('fr-DZ', { maximumFractionDigits: 2 }).format(n || 0);
// p625: لون ثابت لكل عائلة في شريط العائلات
const FAM_COLORS = ['#f97316', '#0ea5e9', '#22c55e', '#e11d48', '#8b5cf6', '#eab308', '#14b8a6', '#ec4899', '#6366f1', '#84cc16'];
const famColor = (f) => { let h = 0; for (const ch of String(f)) h = (h * 31 + ch.charCodeAt(0)) >>> 0; return FAM_COLORS[h % FAM_COLORS.length]; };

// p629: أصوات الكاشير — WebAudio مولّدة محليًا (لا ملفات خارجية)
let __ac = null;
const _actx = () => {
  try {
    if (!__ac) __ac = new (window.AudioContext || window.webkitAudioContext)();
    if (__ac.state === 'suspended') __ac.resume().catch(() => { /* تجاهل */ });
    return __ac;
  } catch (_e) { return null; }
};
const _tone = (freq, delay, dur, type = 'sine', vol = 0.22) => {
  const ac = _actx();
  if (!ac) return;
  try {
    const t0 = ac.currentTime + delay;
    const o = ac.createOscillator();
    const g = ac.createGain();
    o.type = type;
    o.frequency.value = freq;
    g.gain.setValueAtTime(vol, t0);
    g.gain.exponentialRampToValueAtTime(0.001, t0 + dur);
    o.connect(g);
    g.connect(ac.destination);
    o.start(t0);
    o.stop(t0 + dur + 0.03);
  } catch (_e) { /* صوت صامت عند الفشل */ }
};
// p671: ساعة معزولة — تحديث كل ثانية لا يعيد رسم شاشة POS كاملة
function LiveClock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => { const t = setInterval(() => setNow(new Date()), 1000); return () => clearInterval(t); }, []);
  return (
    <span className="text-xs font-bold text-muted-foreground border rounded-lg px-2 py-1 bg-card" dir="ltr" data-testid="pos-clock">
      {String(now.getHours()).padStart(2, '0')}:{String(now.getMinutes()).padStart(2, '0')}:{String(now.getSeconds()).padStart(2, '0')} · {now.toLocaleDateString('fr-DZ')}
    </span>
  );
}

// «بيب» قصير عند إضافة صنف للطلب الحالي
const playAddSound = () => { _tone(880, 0, 0.09, 'sine', 0.22); _tone(1318, 0.06, 0.08, 'sine', 0.12); };
// رنّة علبة النقود «تشا-تشينغ» عند الدفع كاش
const playCashSound = () => { _tone(1568, 0, 0.30, 'sine', 0.26); _tone(2093, 0.08, 0.45, 'sine', 0.20); _tone(2637, 0.08, 0.35, 'triangle', 0.08); };

export default function RestaurantPOSPage() {
  const { language } = useLanguage();
  const isAr = language === 'ar';
  // p602: اسم العرض حسب لغة الواجهة — name_ar للعربية و name_en/name للفرنسية
  const dn = (p) => ((isAr ? (p?.name_ar || p?.name || p?.name_en) : (p?.name_en || p?.name || p?.name_ar)) || '');
  const [mode, setMode] = useState('tables'); // tables | fast | delivery (p624)
  // p624: طلب توصيل من الـ POS
  const [delivOpen, setDelivOpen] = useState(false);
  const [delivName, setDelivName] = useState('');
  const [delivPhone, setDelivPhone] = useState('');
  const [delivAddress, setDelivAddress] = useState('');
  const [delivFee, setDelivFee] = useState('');
  const [selLine, setSelLine] = useState(null);   // p624: السطر المحدد في السلة
  const [dlgFocus, setDlgFocus] = useState(null); // p624: تركيز حوار الصنف 'mods' | 'without'
  // p625: ساعة حية بجانب العنوان + تنقّل + شاشة الزبون الخلفية
  const navigate = useNavigate();
  const [cdOpen, setCdOpen] = useState(false);
  const [cdEnabled, setCdEnabled] = useState(() => { try { return localStorage.getItem('nt_cd_enabled') !== '0'; } catch (_e) { return true; } });
  const [cdLines, setCdLines] = useState(() => { try { return localStorage.getItem('nt_cd_lines') !== '0'; } catch (_e) { return true; } });
  // p626: شاشة الزبون VFD المدمجة في جهاز الكاشير (عبر وكيل المطبخ على 127.0.0.1:18661)
  const [vfdEnabled, setVfdEnabled] = useState(() => { try { return localStorage.getItem('nt_vfd_enabled') !== '0'; } catch (_e) { return true; } });
  const [tables, setTables] = useState([]);
  const [orders, setOrders] = useState([]);
  const [unpaidClosed, setUnpaidClosed] = useState([]);  // p671: طلبات سابقة حُررت بلا تحصيل — قابلة للتحصيل اليدوي
  const [products, setProducts] = useState([]);
  const [ingredients, setIngredients] = useState([]);  // p602
  const [topIds, setTopIds] = useState([]);
  const [topQty, setTopQty] = useState({}); // p591: كميات الأكثر مبيعًا لشريط الإضافة السريعة
  const [payMode, setPayMode] = useState('postpaid');
  const [reqSess, setReqSess] = useState(false);  // p637: منع البيع بدون حصة مفتوحة (إعداد المطعم)
  const [visFamIds, setVisFamIds] = useState([]);  // p642: العائلات المسموح ظهورها في POS (فارغة = الكل)
  const [visDlgOpen, setVisDlgOpen] = useState(false);  // p642: حوار تحديد العائلات الظاهرة
  const [visSel, setVisSel] = useState({});  // p642: تحديد مؤقت داخل الحوار {family_name: bool}
  const [printTicket, setPrintTicket] = useState(true);  // p642: طبع الوصل عند تأكيد الطلب/الدفع — اختياري
  const [payDlg, setPayDlg] = useState(null);  // {flow:'send'|'bill', orderId?, total (المتبقي), fullTotal}
  const [payMethod, setPayMethod] = useState('cash');
  const [payBusy, setPayBusy] = useState(false);
  const payLockRef = useRef(false);
  const posSeqRef = useRef(0);
  const debTimerRef = useRef(null);
  const [cashRecv, setCashRecv] = useState('');  // p643: المبلغ المستلم من الزبون — يُحسب منه الباقي
  const [selTable, setSelTable] = useState(null);
  const [cart, setCart] = useState([]); // {key, product_id, name, price, qty, mods}
  const [search, setSearch] = useState('');
  const [fam, setFam] = useState('');
  const [modFor, setModFor] = useState(null);   // p561: مجموعة البطاقة المفتوحة {base, variants, image_url}
  const [modSel, setModSel] = useState({});
  const [remSel, setRemSel] = useState([]);  // p621: «بدون» — مكوّنات يحذفها الزبون من الصنف المختار
  const [selVar, setSelVar] = useState(null);    // p561: المتغير/الحجم المختار داخل الحوار
  const [custPrice, setCustPrice] = useState(''); // p561: سعر مخصص (اختياري)
  // p674-F1: تعديل سعر الحجم نهائياً في بطاقة المنتج (لجميع المنتجات ذات الأحجام)
  const [sizePriceMode, setSizePriceMode] = useState(false);
  const [sizePriceDrafts, setSizePriceDrafts] = useState({});
  const [sizePriceSaving, setSizePriceSaving] = useState(false);
  const [sending, setSending] = useState(false);
  const [bill, setBill] = useState(null); // order being billed (table mode)
  const [discType, setDiscType] = useState('percent');
  const [discValue, setDiscValue] = useState('');
  const [custPhone, setCustPhone] = useState('');  // p356: ولاء
  const [exportOpen, setExportOpen] = useState(false);  // p478
  // p558: لوحة العمليات اليومية
  const [opsOpen, setOpsOpen] = useState(false);
  const [ops, setOps] = useState(null);
  const [opsBusy, setOpsBusy] = useState(false);
  const [wasteSearch, setWasteSearch] = useState('');
  const [wasteSel, setWasteSel] = useState({});
  const [wasteNote, setWasteNote] = useState('');
  const [wasteLog, setWasteLog] = useState([]);
  // p588b: مبيعات اليوم حسب العائلة (شريط أعلى الصفحة)
  const [famStats, setFamStats] = useState([]);
  // p589: تعديل سطر موجود في الطلب (إضافات/حجم/سعر)
  const [editKey, setEditKey] = useState(null);
  // p633: طلبات اليوم (استدعاء/تحويل) + حصة العمل + تقرير المبيعات
  const [todayOpen, setTodayOpen] = useState(false);
  const [todayOrders, setTodayOrders] = useState([]);
  const [todayBusy, setTodayBusy] = useState(false);
  const [orderRange, setOrderRange] = useState('today');
  const [orderFrom, setOrderFrom] = useState(() => localDateKey());
  const [orderTo, setOrderTo] = useState(() => localDateKey());
  const [typeFor, setTypeFor] = useState(null);   // الطلب المفتوح لتحويل نوعه
  const [typeTable, setTypeTable] = useState('');
  const [typeName, setTypeName] = useState('');
  const [typePhone, setTypePhone] = useState('');
  const [typeFee, setTypeFee] = useState('');
  const [editingOrder, setEditingOrder] = useState(null); // طلب مُستدعى للتعديل في السلة
  const [reprintAfterEdit, setReprintAfterEdit] = useState(false); // p640: التعديل صامت افتراضيًا — فعّل لطبع وصل مطبخ معدّل
  const [sess, setSess] = useState(null);
  const [sessStats, setSessStats] = useState(null);  // p637: إحصائيات الحصة المفتوحة
  const [sessOpen, setSessOpen] = useState(false);
  const [sessCash, setSessCash] = useState('');
  const [sessNotes, setSessNotes] = useState('');
  const [sessTransfer, setSessTransfer] = useState(true);
  const [sessBusy, setSessBusy] = useState(false);
  const [salesOpen, setSalesOpen] = useState(false);
  const [salesRange, setSalesRange] = useState('today'); // today | week | month | custom
  const [salesFrom, setSalesFrom] = useState('');
  const [salesTo, setSalesTo] = useState('');
  const [salesData, setSalesData] = useState(null);
  const [salesBusy, setSalesBusy] = useState(false);
  // p651/F7: وجبة موظف — استهلاك وصفة بتكلفة فقط، بلا بيع ولا إيراد
  const [smOpen, setSmOpen] = useState(false);
  const [smProduct, setSmProduct] = useState('');
  const [smQty, setSmQty] = useState('1');
  const [smWorkerId, setSmWorkerId] = useState('');
  const [smWorkers, setSmWorkers] = useState([]);
  const [smNote, setSmNote] = useState('');
  const [smBusy, setSmBusy] = useState(false);
  // p633: لحظة محلية بصيغة UTC المطابقة لتخزين المبيعات النصي (+00:00)
  const srvISO = (d) => d.toISOString().slice(0, 19) + '+00:00';

  // p457: أفضل زبائن الصالة PDF (90 يومًا)
  const downloadTopCustPdf = async () => {
    try {
      const res = await apiClient.get('/restaurant/top-customers.pdf?days=90', { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'top-customers-90d.pdf';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل PDF' : 'Echec PDF'); }
  };

  // p458: تقرير الإضافات CSV (BOM عربي لـ Excel — 30 يومًا)
  const downloadModCsv = async () => {
    try {
      const res = await apiClient.get('/restaurant/modifiers.csv?days=30', { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'modifiers-30d.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };

  // p466: توزيع تكرار الزبائن CSV (BOM عربي لـ Excel — 90 يومًا)
  const downloadFreqCsv = async () => {
    try {
      const res = await apiClient.get('/restaurant/customer-frequency.csv?days=90', { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'customer-frequency-90d.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };

  // p464: الزبائن الخامدون CSV (BOM عربي لـ Excel — خمول 14+ يومًا)
  const downloadDormantCsv = async () => {
    try {
      const res = await apiClient.get('/restaurant/dormant-customers.csv?min_idle=14', { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'dormant-customers-14d.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };

  // p454: أفضل زبائن الصالة CSV (BOM عربي لـ Excel — 90 يومًا)
  const downloadTopCustCsv = async () => {
    try {
      const res = await apiClient.get('/restaurant/top-customers.csv?days=90', { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'top-customers-90d.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };

  // p452: ربحية الأصناف CSV (BOM عربي لـ Excel — 30 يومًا)
  const downloadProfitCsv = async () => {
    try {
      const res = await apiClient.get('/restaurant/items-profit.csv?days=30', { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'items-profit-30d.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };

  // p436: مبيعات الفئات CSV (BOM عربي لـ Excel — 30 يومًا)
  const downloadCatCsv = async () => {
    try {
      const res = await apiClient.get('/restaurant/category-sales.csv?days=30', { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'category-sales-30d.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };

  // p434: تصدير الأقل مبيعًا CSV (يشمل الصفري — BOM عربي لـ Excel)
  const downloadBottomCsv = async () => {
    try {
      const res = await apiClient.get('/restaurant/bottom-sellers.csv?days=30', { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'bottom-sellers-30d.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };

  // p422: تصدير الأكثر مبيعًا CSV (BOM عربي لـ Excel — 30 يومًا)
  const downloadTopCsv = async () => {
    try {
      const res = await apiClient.get('/restaurant/top-sellers.csv?days=30', { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'top-sellers-30d.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };

  const fetchAll = useCallback(async () => {
    const seq = ++posSeqRef.current;
    try {
      const [t, o, p, pm, fs, ig, sc] = await Promise.all([
        apiClient.get('/restaurant/tables'),
        apiClient.get('/restaurant/kitchen-orders?all=1&for_pos=1'),
        apiClient.get('/products?limit=1000'),
        apiClient.get('/restaurant/settings/orders').catch(() => ({ data: {} })),
        apiClient.get('/restaurant/family-sales').catch(() => ({ data: { families: [] } })),
        apiClient.get('/products?limit=1000&kind=ingredient').catch(() => ({ data: [] })),  // p602: أسماء المكوّنات لترجمة الإضافات
        apiClient.get('/daily-sessions/current').catch(() => ({ __err: true })),  // p636+p637
      ]);
      // p636: عدّادات الأصناف السريعة تتبع الحصة المفتوحة — تُصفَّر عند غلقها وتبدأ من صفر مع الجديدة
      // p637: مزامنة حالة الحصة مع مؤقّت الجلب — يُعتمد عليها في منع البيع بدون حصة
      let tp = null;
      if (!sc.__err) {
        const _so = sc.data || null;
        setSess(_so);
        tp = (_so && _so.opened_at)
          ? await apiClient.get('/restaurant/top-sellers?since=' + encodeURIComponent(_so.opened_at)).catch(() => null)
          : { data: { top: [] } };
      }
      if (seq !== posSeqRef.current) return;  // p671: لا يستبدل رد قديم بيانات أحدث
      setTables(t.data || []);
      setOrders((o.data || []).filter(x => !['served', 'cancelled'].includes(x.status)));
      setProducts(((p.data && p.data.items) || p.data || []).filter(x => Number(x.retail_price) > 0 && x.is_active !== false));
      if (tp) {  // p637: خطأ الشبكة يُبقي العدّادات السابقة
        const _tp = tp.data?.top || [];
        setTopIds(_tp.map(x => x.product_id));
        const _tq = {}; _tp.forEach(x => { _tq[x.product_id] = x.qty; }); setTopQty(_tq);
      }
      setPayMode(pm.data?.payment_mode || 'postpaid');
      setReqSess(!!(pm.data && pm.data.require_open_session));  // p637
      setVisFamIds(Array.isArray(pm.data?.visible_family_ids) ? pm.data.visible_family_ids : []);  // p642
      setFamStats(fs.data?.families || []);
      setIngredients(((ig.data && ig.data.items) || ig.data || []));  // p602
    } catch (_e) { /* صامت */ }
  }, []);

  const scheduleFetchAll = useCallback(() => {
    if (debTimerRef.current) clearTimeout(debTimerRef.current);
    debTimerRef.current = setTimeout(() => { debTimerRef.current = null; fetchAll(); }, 1200);
  }, [fetchAll]);

  useEffect(() => {
    fetchAll();
    startRealtime();
    const un1 = onEvent('kitchen_order.created', scheduleFetchAll);
    const un2 = onEvent('kitchen_order.updated', scheduleFetchAll);
    const poll = setInterval(fetchAll, 20000);
    return () => { un1 && un1(); un2 && un2(); clearInterval(poll); if (debTimerRef.current) clearTimeout(debTimerRef.current); stopRealtime(); };
  }, [fetchAll, scheduleFetchAll]);

  const fetchUnpaidClosed = useCallback(async () => {
    try {
      const r = await apiClient.get('/restaurant/kitchen-orders?all=1&unpaid_closed=1');
      setUnpaidClosed(r.data || []);
    } catch (_e) { /* صامت */ }
  }, []);

  useEffect(() => {
    if (todayOpen) fetchUnpaidClosed();
  }, [todayOpen, fetchUnpaidClosed]);

  useEffect(() => {
    if (!exportOpen) return;
    const handler = (ev) => {
      const el = ev.target;
      if (!el || !el.closest) return;
      if (el.closest('[data-testid="pos-export-menu"]') || el.closest('[data-testid="pos-export-menu-mob"]') ||
          el.closest('[data-testid="pos-export-desktop-btn"]') || el.closest('[data-testid="pos-export-menu-btn"]')) return;
      setExportOpen(false);
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, [exportOpen]);

  // p642: حفظ العائلات الظاهرة — كلها محددة = قائمة فارغة (إظهار الكل)
  const saveVisibleFamilies = async () => {
    try {
      const ids = families.filter(f => visSel[f]).map(f => famIdOf[f]).filter(Boolean);
      const allChecked = families.every(f => visSel[f]);
      await apiClient.put('/restaurant/settings/orders', {
        payment_mode: payMode,
        visible_family_ids: allChecked ? [] : ids,
      });
      setVisFamIds(allChecked ? [] : ids);
      setVisDlgOpen(false);
      toast.success(isAr ? 'حُفظت العائلات الظاهرة في POS' : 'Familles visibles enregistrees');
    } catch (e) { toast.error(errText(e)); }
  };

  const dishes = useMemo(() => {
    let list = products;
    if (visFamIds.length) list = list.filter(p => !p.family_id || visFamIds.includes(p.family_id));  // p642: إخفاء منتجات العائلات غير المسموحة
    if (search.trim()) {
      const q = search.trim();
      list = list.filter(p => (p.name_ar || '').includes(q) || (p.name || '').toLowerCase().includes(q.toLowerCase()) || (p.name_en || '').toLowerCase().includes(q.toLowerCase()) || (p.barcode || '') === q);  // p602: بحث بالاسمين
    }
    if (fam) list = list.filter(p => (p.family_name || '') === fam);
    const rank = new Map(topIds.map((id, i) => [id, i]));
    return [...list].sort((a, b) => (rank.get(a.id) ?? 9999) - (rank.get(b.id) ?? 9999));
  }, [products, search, fam, topIds, visFamIds]);

  // p668: الملخص اليومي + تسجيل الهدر فقط (بلا أجور/مشتريات/مصاريف سريعة)
  const fetchOps = useCallback(async () => {
    try {
      const [d, w] = await Promise.all([
        apiClient.get('/restaurant/daily-ops'),
        apiClient.get('/production/waste?days=1').catch(() => ({ data: [] })),
      ]);
      setOps(d.data || null);
      const todayKey = localDateKey();
      setWasteLog((Array.isArray(w.data) ? w.data : []).filter(x =>
        x.reason !== 'staff_meal' && localDateKey(x.created_at) === todayKey));
    } catch (_e) { /* صامت */ }
  }, []);

  const wasteProducts = useMemo(() => {
    const q = wasteSearch.trim().toLowerCase();
    return products.filter(p =>
      (p.kind || 'final') !== 'ingredient' && !p.is_non_stockable && Number(p.quantity || 0) > 0
    ).filter(p => !q || dn(p).toLowerCase().includes(q) ||
      (p.name_ar || '').toLowerCase().includes(q) ||
      (p.name || '').toLowerCase().includes(q) ||
      (p.barcode || '').toLowerCase().includes(q));
  }, [products, wasteSearch, isAr]);  // eslint-disable-line react-hooks/exhaustive-deps

  const toggleWasteProduct = (id) => {
    setWasteSel(prev => {
      const next = { ...prev };
      if (Object.prototype.hasOwnProperty.call(next, id)) delete next[id];
      else next[id] = '1';
      return next;
    });
  };

  const addSelectedWaste = async () => {
    const entries = Object.entries(wasteSel);
    if (!entries.length) { toast.error(isAr ? 'اختر منتجًا واحدًا على الأقل' : 'Sélectionnez au moins un produit'); return; }
    for (const [pid, rawQty] of entries) {
      const p = products.find(x => x.id === pid);
      const qty = Number(String(rawQty).replace(',', '.'));
      if (!p || !Number.isFinite(qty) || qty <= 0) {
        toast.error(isAr ? 'تحقق من كميات الهدر المحددة' : 'Vérifiez les quantités'); return;
      }
      if (qty > Number(p.quantity || 0)) {
        toast.error((isAr ? 'الكمية تتجاوز المخزون لـ ' : 'Stock insuffisant pour ') + dn(p));
        return;
      }
    }
    setOpsBusy(true);
    const done = [];
    const failures = [];
    for (const [pid, rawQty] of entries) {
      try {
        await apiClient.post('/production/waste', {
          product_id: pid,
          quantity: Number(String(rawQty).replace(',', '.')),
          reason: ('نهاية العمل — هدر/هالك' + (wasteNote.trim() ? ' — ' + wasteNote.trim() : '')).slice(0, 300),
        });
        done.push(pid);
      } catch (e) {
        failures.push(errText(e));
      }
    }
    if (done.length) {
      setWasteSel(prev => { const n = { ...prev }; done.forEach(id => delete n[id]); return n; });
      toast.success((isAr ? 'سُجّل الهدر لـ ' : 'Perte enregistrée : ') + done.length + (isAr ? ' أصناف' : ' produits'));
      await fetchOps();
      fetchAll();
    }
    if (failures.length) toast.error(failures[0]);
    setWasteNote('');
    setOpsBusy(false);
  };

  const families = useMemo(() => [...new Set(products.map(p => p.family_name).filter(Boolean))], [products]);
  const famIdOf = useMemo(() => { const m = {}; for (const p of products) if (p.family_name && p.family_id && !m[p.family_name]) m[p.family_name] = p.family_id; return m; }, [products]);  // p642: اسم العائلة -> معرفها
  const visibleFamilies = useMemo(() => !visFamIds.length ? families : families.filter(f => visFamIds.includes(famIdOf[f])), [families, visFamIds, famIdOf]);  // p642: القائمة البيضاء — فارغة تعني الكل
  // p642: إن أُخفيت العائلة المحددة حاليًا نرجع إلى «الكل»
  useEffect(() => {
    if (fam && visFamIds.length && !visFamIds.includes(famIdOf[fam])) setFam('');
  }, [fam, visFamIds, famIdOf]);
  const prodById = useMemo(() => new Map([...ingredients, ...products].map(p => [p.id, p])), [products, ingredients]);  // p602: ترجمة الإضافات وسطر السلة
  const familyAr = useMemo(() => { const m = {}; for (const p of products) if (p.family_name && !m[p.family_name]) m[p.family_name] = p.family_name_ar || ''; return m; }, [products]);  // p602
  // p561: أيقونة العائلة = أول صورة منتج فيها
  const familyImgs = useMemo(() => {
    const m = {};
    for (const p of products) if (p.family_name && p.image_url && !m[p.family_name]) m[p.family_name] = p.image_url;
    return m;
  }, [products]);
  // p561: دمج أحجام المنتج الواحد (L/XL/MEGA) في بطاقة واحدة
  const SIZE_RE = /\s+(?:حجم\s*(MEGA|XL|L)|(قطعة|بلاطو|نصف|غير ربع|كامل|كويس|صدر)|(MEGA|XL|L|Part|Plateau|½|¾|entier|entière|grand))$/; // p590: \s+ إلزامية حتى لا تلتهم «1L» الخاصة بالمشروبات + كلمات الأحجام الفرنسية
  const GRP_AR = { 'Suppléments': 'إضافات' };  // p602: ترجمة أسماء مجموعات الإضافات
  const SIZE_ORDER = { 'كويس': -2, 'صدر': -1, 'قطعة': 0, 'Part': 0, 'نصف': 0, '½': 0, 'L': 1, 'غير ربع': 1, '¾': 1, 'XL': 2, 'كامل': 2, 'entier': 2, 'entière': 2, 'grand': 2, 'MEGA': 3, 'بلاطو': 4, 'Plateau': 4 };
  // p646: شبكة الأصناف بلا صور — لون مميز لكل عائلة، اسم كبير واضح
  const FAM_PALETTE = [
    ['bg-amber-50 border-amber-400', 'text-amber-950', 'text-amber-700'],
    ['bg-sky-50 border-sky-400', 'text-sky-950', 'text-sky-700'],
    ['bg-emerald-50 border-emerald-400', 'text-emerald-950', 'text-emerald-700'],
    ['bg-rose-50 border-rose-400', 'text-rose-950', 'text-rose-700'],
    ['bg-violet-50 border-violet-400', 'text-violet-950', 'text-violet-700'],
    ['bg-orange-50 border-orange-400', 'text-orange-950', 'text-orange-700'],
    ['bg-teal-50 border-teal-400', 'text-teal-950', 'text-teal-700'],
    ['bg-fuchsia-50 border-fuchsia-400', 'text-fuchsia-950', 'text-fuchsia-700'],
    ['bg-cyan-50 border-cyan-400', 'text-cyan-950', 'text-cyan-700'],
    ['bg-lime-50 border-lime-400', 'text-lime-950', 'text-lime-700'],
    ['bg-indigo-50 border-indigo-400', 'text-indigo-950', 'text-indigo-700'],
    ['bg-red-50 border-red-400', 'text-red-950', 'text-red-700'],
  ];
  const famPal = (g) => {
    const fi = families.indexOf(g.variants[0].family_name);
    return FAM_PALETTE[(fi < 0 ? 0 : fi) % FAM_PALETTE.length];
  };
  const dishGroups = useMemo(() => {
    const map = new Map();
    for (const p of dishes) {
      const nm = dn(p);  // p602
      const mt = nm.match(SIZE_RE);
      const base = mt ? nm.replace(SIZE_RE, '').trim() : nm;
      if (!map.has(base)) map.set(base, []);
      map.get(base).push(p);
    }
    return [...map.entries()].map(([base, list]) => {
      list.sort((a, b) => {
        const ma = (dn(a)).match(SIZE_RE);  // p602
        const mb = (dn(b)).match(SIZE_RE);  // p602
        return (SIZE_ORDER[ma?.[1] || ma?.[2] || ma?.[3]] ?? 5) - (SIZE_ORDER[mb?.[1] || mb?.[2] || mb?.[3]] ?? 5);
      });
      return { base, variants: list, image_url: list.find(x => x.image_url)?.image_url || '', top: list.some(x => topIds.includes(x.id)) };
    });
  }, [dishes, topIds, isAr]);  // p602: إعادة التجميع عند تبديل اللغة
  // p591: شريط الأكثر مبيعًا تحت البحث — دمج الأحجام كبطاقات الشبكة نفسها
  // p644: أيقونات الأكثر مبيعًا أُزيلت بطلب المالك — يبقى ترتيب الأصناف حسب الشهرة خفيًا
  // p494h: حلّ الطاولة من أحدث لقطة — selTable يبقى كائنًا قديمًا active_order_id=null بعد الإرسال فيخفي زر الفاتورة
  const tableOrder = useCallback((t) => {
    const fresh = tables.find(x => x.id === t?.id) || t;
    return orders.find(o => o.id === fresh?.active_order_id);
  }, [orders, tables]);

  const addDish = (p, mods = [], customPrice = null, removed = [], takeaway = false) => {
    playAddSound();
    const delta = mods.reduce((a, m) => a + (Number(m.price_delta) || 0), 0);
    const base = customPrice != null && customPrice !== '' && !isNaN(Number(customPrice)) ? Number(customPrice) : (Number(p.retail_price) || 0);
    const key = p.id + '|' + mods.map(m => m.option).join('+') + '|' + base + '|' + (removed || []).map(x => x.product_id).sort().join('+') + '|' + (takeaway ? 'T' : 'N');  // p671: مفتاح يتضمن علم سفري
    setCart(prev => {
      const ex = prev.find(o => o.key === key);
      if (ex) return prev.map(o => o.key === key ? { ...o, qty: o.qty + 1 } : o);
      return [...prev, { key, product_id: p.id, name: dn(p), price: base + delta, qty: 1, mods, removed, takeaway: !!takeaway }];
    });
  };
  const setQty = (key, q) => setCart(prev => q <= 0 ? prev.filter(o => o.key !== key) : prev.map(o => o.key === key ? { ...o, qty: q } : o));
  const setTakeaway = (key, nextVal) => setCart(prev => {
    const t = prev.find(o => o.key === key);
    if (!t) return prev;
    const nk = key.replace(/\|(T|N)$/, nextVal ? '|T' : '|N');
    const rest = prev.filter(o => o.key !== key);
    if (rest.some(o => o.key === nk)) return rest.map(o => o.key === nk ? { ...o, qty: o.qty + t.qty } : o);
    return [...rest, { ...t, key: nk, takeaway: !!nextVal }];
  });
  // p589: تعديل سعر الوحدة يدويًا من سطر الطلب
  const setPrice = (key, v) => setCart(prev => prev.map(o => o.key === key ? { ...o, price: Math.max(0, Number(v) || 0) } : o));
  // p589: فتح حوار الصنف لتعديل سطر موجود (حجم + إضافات + سعر مخصص معبأة مسبقًا)
  const openEditLine = (o) => {
    const p = products.find(x => x.id === o.product_id);
    if (!p) { toast.error(isAr ? 'المنتج غير موجود' : 'Produit introuvable'); return; }
    const nm = dn(p);  // p602
    const mt = nm.match(SIZE_RE);
    const base = mt ? nm.replace(SIZE_RE, '').trim() : nm;
    const list = products.filter(x => {
      const n2 = dn(x);  // p602
      const m2 = n2.match(SIZE_RE);
      return (m2 ? n2.replace(SIZE_RE, '').trim() : n2) === base;
    }).sort((a, b) => {
      const ma = (dn(a)).match(SIZE_RE);  // p602
      const mb = (dn(b)).match(SIZE_RE);  // p602
      return (SIZE_ORDER[ma?.[1] || ma?.[2] || ma?.[3]] ?? 5) - (SIZE_ORDER[mb?.[1] || mb?.[2] || mb?.[3]] ?? 5);
    });
    const pre = {};
    for (const m of (o.mods || [])) (pre[m.group] = pre[m.group] || []).push(m.option);
    const delta = (o.mods || []).reduce((a, m) => a + (Number(m.price_delta) || 0), 0);
    const basePrice = o.price - delta;
    setEditKey(o.key);
    setModFor({ base, variants: list, image_url: list.find(x => x.image_url)?.image_url || '' });
    setSelVar(p);
    setModSel(pre);
    setRemSel((o.removed || []).map(x => x.product_id));  // p621
    setCustPrice(basePrice !== (Number(p.retail_price) || 0) ? String(basePrice) : '');
  };
  const modBaseKey = modFor ? modFor.base : null;
  useEffect(() => { setSizePriceMode(false); setSizePriceDrafts({}); }, [modBaseKey]);
  const saveSizePrices = async (onlyId = null) => {
    if (!modFor || sizePriceSaving) return;
    const targets = (modFor.variants || []).filter(v => {
      if (onlyId && v.id !== onlyId) return false;
      const raw = sizePriceDrafts[v.id];
      if (raw === undefined || raw === '') return false;
      const np = Number(raw);
      return isFinite(np) && np > 0 && Math.abs(np - (Number(v.retail_price) || 0)) > 1e-9;
    });
    if (!targets.length) { toast.info(isAr ? 'لا توجد أسعار معدّلة لحفظها (السعر يجب أن يكون أكبر من 0)' : 'Aucun prix modifie valide'); return; }
    setSizePriceSaving(true);
    let okCount = 0;
    try {
      for (const v of targets) {
        const np = Math.round(Number(sizePriceDrafts[v.id]) * 100) / 100;
        await apiClient.put(`/products/${v.id}`, { retail_price: np });
        okCount += 1;
        const upd = (arr) => (arr || []).map(x => x.id === v.id ? { ...x, retail_price: np } : x);
        setProducts(upd);
        setModFor(prev => prev ? { ...prev, variants: upd(prev.variants) } : prev);
        setSelVar(prev => (prev && prev.id === v.id) ? { ...prev, retail_price: np } : prev);
        setSizePriceDrafts(prev => ({ ...prev, [v.id]: String(np) }));
      }
      toast.success(isAr ? `حُفظت أسعار ${okCount} حجم في قائمة الأسعار` : `${okCount} prix enregistres`);
    } catch (e) {
      toast.error((isAr ? 'تعذّر حفظ بعض الأسعار: ' : 'Echec sauvegarde: ') + errText(e));
    } finally {
      setSizePriceSaving(false);
    }
  };

  const total = cart.reduce((s, o) => s + o.price * o.qty, 0);
  const count = cart.reduce((s, o) => s + o.qty, 0);

  // p625: ساعة حية — تحديث كل ثانية مثل ساعة شريط مهام ويندوز

  // p625: حجم تلقائي — توافق الواجهة مع كل مقاسات الشاشات عبر تحجيم وحدة rem الجذرية
  useEffect(() => {
    const apply = () => {
      const sc = Math.min(Math.max(window.innerWidth / 1600, 0.78), 1.2);
      document.documentElement.style.fontSize = (16 * sc).toFixed(2) + 'px';
    };
    apply();
    window.addEventListener('resize', apply);
    return () => { window.removeEventListener('resize', apply); document.documentElement.style.fontSize = ''; };
  }, []);

  // p625: بث السلة لحظيًا لشاشة الزبون الخلفية (نفس الجهاز والمتصفح) — BroadcastChannel + localStorage احتياطي
  useEffect(() => {
    if (!cdEnabled) return;
    const snap = {
      total, count,
      lines: cdLines ? cart.map(o => ({
        name: (prodById.get(o.product_id) ? dn(prodById.get(o.product_id)) : o.name),
        qty: o.qty, price: o.price,
        mods: (o.mods || []).map(m => (m.product_id && prodById.get(m.product_id)) ? dn(prodById.get(m.product_id)) : m.option),
        removed: (o.removed || []).map(x => (x.product_id && prodById.get(x.product_id)) ? dn(prodById.get(x.product_id)) : x.name),
      })) : [],
      ts: Date.now(),
    };
    try {
      if ('BroadcastChannel' in window) {
        if (!window.__ntcd) window.__ntcd = new BroadcastChannel('nt-customer-display');
        window.__ntcd.postMessage(snap);
      }
      localStorage.setItem('nt_cust_display', JSON.stringify(snap));
    } catch (_e) { /* بث صامت */ }
  }, [cart, total, count, cdEnabled, cdLines]);  // eslint-disable-line react-hooks/exhaustive-deps

  // p626: دفع المجموع لشاشة VFD المدمجة — عبر المنصة (المتصفحات تمنع الاتصال المحلي المباشر من صفحة https)
  // الوكيل على جهاز الكاشير يستطلع المنصة كل ~2.5ث ويعرض المجموع على الشاشة الزرقاء
  useEffect(() => {
    if (!vfdEnabled) return;
    const t = setTimeout(() => {
      apiClient.put('/kitchen-print/display-total', { total }).catch(() => { /* إرسال صامت */ });
    }, 400);
    return () => clearTimeout(t);
  }, [total, vfdEnabled]);  // eslint-disable-line react-hooks/exhaustive-deps

  // p625: فتح نافذة شاشة الزبون — تُسحب إلى الشاشة الخلفية ثم F11
  const openCustDisplay = () => {
    const w = window.open('/customer-display', 'nt_cust_display', 'popup=yes,width=900,height=650');
    if (!w) toast.error(isAr ? 'اسمح بالنوافذ المنبثقة ثم أعد المحاولة' : 'Autorisez les popups');
  };

  const payload = () => ({
    table_id: mode === 'tables' ? selTable?.id : null,
    items: cart.map(o => ({
      product_id: o.product_id, unit_price: o.price, product_name: o.name, quantity: o.qty,
      takeaway: !!o.takeaway,  // p643: سفري — يُطبع في جزء مستقل بوصل المطبخ
      modifiers: o.mods.length ? o.mods : null,
      removed_ingredients: (o.removed || []).length ? o.removed : null,  // p621: «بدون»
      note: [o.mods.length ? o.mods.map(m => m.option).join(' + ') : null,
             (o.removed || []).length ? (isAr ? 'بدون: ' : 'Sans: ') + o.removed.map(x => x.name).join(', ') : null]
            .filter(Boolean).join(' | ') || null,  // p621
    })),
    source: 'pos',
    customer_phone: custPhone.trim() || null,  // p356
    print_ticket: printTicket,  // p642: تأكيد الطلب دون طبع وصل المطبخ عند إطفاء الخيار
  });

  const sendToKitchen = async () => {
    if (!cart.length || sending) return;
    if (reqSess && !sess) {  // p637: منع البيع بدون حصة مفتوحة
      toast.error(isAr ? 'حصة العمل مغلقة — افتح الحصة أولًا قبل البيع' : "Ouvrez la session de travail d'abord");
      setSessOpen(true);
      return;
    }
    if (mode === 'tables' && !selTable) { toast.error(isAr ? 'اختر طاولة أولًا' : 'Choisissez une table'); return; }
    setSending(true);
    try {
      const r = await apiClient.post('/restaurant/kitchen-orders', payload());
      toast.success((isAr ? 'أُرسل للمطبخ ' : 'Envoye ') + (r.data.code || ''));
      setCart([]);
      setCustPhone('');
      setEditingOrder(null);  // p633
      fetchAll();
      return r.data;
    } catch (e) { toast.error(errText(e)); }
    finally { setSending(false); }
  };

  // p643: الدفع يمر عبر حوار المبلغ المستلم — الباقي يُحسب ويُسجَّل تلقائيًا
  const sendAndPay = () => {
    if (!cart.length || sending) return;
    playCashSound();
    setPayMethod('cash');
    setCashRecv(String(total));
    setPayDlg({ flow: 'send', orderId: null, total, fullTotal: total });
  };

  const payOrder = (oid) => {
    const ord = orders.find(o => o.id === oid) || todayOrders.find(o => o.id === oid) || unpaidClosed.find(o => o.id === oid) || bill || {};
    const full = Number(ord.final_total ?? ord.total ?? 0);
    const rem = ord.remaining_total !== null && ord.remaining_total !== undefined ? Number(ord.remaining_total) : full;  // p671: المبلغ المتبقي فعليًا
    playCashSound();
    setPayMethod('cash');
    setCashRecv(String(rem));
    setPayDlg({ flow: 'bill', orderId: oid, total: rem, fullTotal: full });
  };

  // p643: تأكيد الدفع من الحوار — يرسل received للخادم الذي يحسب الباقي ويوثقه في الفاتورة
  const confirmPay = async () => {
    if (!payDlg || payLockRef.current) return;  // p671: قفل متزامن ضد النقر المزدوج
    const isCash = payMethod === 'cash';
    const recv = Math.round((Number(String(cashRecv).replace(',', '.')) || 0) * 100) / 100;
    if (isCash && recv + 1e-9 < payDlg.total) { toast.error(isAr ? 'المبلغ المستلم أقل من المتبقي المطلوب' : 'Montant insuffisant'); return; }
    const payBody = { method: payMethod, receipt: printTicket, ...(isCash ? { received: recv } : {}) };
    payLockRef.current = true;
    setPayBusy(true);
    try {
      let _pr;
      if (payDlg.flow === 'send') {
        const ord = await sendToKitchen();
        if (!ord) return;
        // p671: تحويل فوري لدفع الطلب المُنشأ — إن فشل الدفع بعدها يُعاد على نفس الطلب
        const rem = ord.remaining_total !== null && ord.remaining_total !== undefined ? Number(ord.remaining_total) : Number(ord.final_total ?? ord.total ?? payDlg.total);
        setPayDlg({ flow: 'bill', orderId: ord.id, total: rem, fullTotal: Number(ord.final_total ?? ord.total ?? payDlg.total) });
        _pr = await apiClient.post(`/restaurant/kitchen-orders/${ord.id}/pay`, payBody);
        const _chg = _pr.data?.payment?.change_returned ?? _pr.data?.change_returned; const changeTxt = isCash && _chg > 0 ? ` — ${isAr ? 'الباقي' : 'Monnaie'} ${fmt(_chg)} ${isAr ? 'دج' : 'DA'}` : '';
        toast.success((isAr ? (isCash ? 'دُفع كاش — الطلب في المطبخ' : 'دُفع بالبطاقة — الطلب في المطبخ') : 'Paye') + changeTxt);
        if (_pr.data?.loyalty_earned) toast.success(isAr ? `كسب الزبون ${_pr.data.loyalty_earned} نقطة ولاء` : `+${_pr.data.loyalty_earned} pts`);
      } else {
        _pr = await apiClient.post(`/restaurant/kitchen-orders/${payDlg.orderId}/pay`, payBody);
        const _chg = _pr.data?.payment?.change_returned ?? _pr.data?.change_returned; const changeTxt = isCash && _chg > 0 ? ` — ${isAr ? 'الباقي' : 'Monnaie'} ${fmt(_chg)} ${isAr ? 'دج' : 'DA'}` : '';
        toast.success((isAr ? 'أُكّد الدفع' : 'Paiement confirme') + changeTxt);
        if (_pr.data?.loyalty_earned) toast.success(isAr ? `كسب الزبون ${_pr.data.loyalty_earned} نقطة ولاء` : `+${_pr.data.loyalty_earned} pts`);
        setBill(null);
      }
      setPayDlg(null);
      fetchAll();
      fetchTodayOrders();
      fetchUnpaidClosed();
    } catch (e) {
      toast.error(errText(e));
      fetchTodayOrders();
      fetchUnpaidClosed();
    } finally {
      payLockRef.current = false;
      setPayBusy(false);
    }
  };

  const applyDiscount = async (oid) => {
    try {
      const r = await apiClient.post(`/restaurant/kitchen-orders/${oid}/discount`, { type: discType, value: Number(discValue) });
      toast.success(isAr ? 'طُبّق الخصم' : 'Remise appliquee');
      setDiscValue('');
      if (r.data) setBill(prev => (prev && prev.id === oid ? r.data : prev));  // p671: استجابة الخادم الحديثة
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };

  const checkoutTable = async (t) => {
    try {
      await apiClient.post(`/restaurant/tables/${t.id}/checkout`, {});
      toast.success(isAr ? 'حُرّرت الطاولة' : 'Table liberee');
      setBill(null); setSelTable(null);
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };

  const billOrder = bill ? (orders.find(o => o.id === bill.id) || bill) : null;
  const qrPending = orders.filter(o => o.needs_approval && o.status !== 'cancelled').length;  // p644: طلبات QR بانتظار الموافقة — شارة على زر طلبات اليوم

  // p624: فتح حوار الصنف على قسم الإضافات أو «بدون» لسطر محدد من السلة
  const openOpts = (kind, focus, explicit) => {
    // p624: بلا تحديد صريح نأخذ آخر سطر — الأحدث غالبًا هو المقصود؛ p625: أو سطر ممرر مباشرة من أيقونته
    const target = explicit || cart.find(o => o.key === selLine) || (cart.length ? cart[cart.length - 1] : null);
    if (!target) { toast.error(isAr ? 'السلة فارغة — أضف صنفًا أولًا' : "Panier vide"); return; }
    const prod = prodById.get(target.product_id) || {};
    if (focus === 'without' && !(prod.removable_ingredients || []).length) {
      toast(isAr ? 'لا توجد مكوّنات قابلة للحذف في هذا الصنف' : "Rien a retirer pour cet article"); return;
    }
    if (focus === 'mods' && !(prod.modifier_groups || []).length) {
      toast(isAr ? 'لا توجد إضافات لهذا الصنف' : "Aucune option pour cet article"); return;
    }
    setDlgFocus(focus);
    openEditLine(target);
  };

  // p624: إرسال طلب توصيل — يولّد طلب مطبخ مرافقًا (source=delivery) في الخادم
  const sendDelivery = async () => {
    if (!cart.length || sending) return;
    if (reqSess && !sess) {  // p637: منع البيع بدون حصة مفتوحة
      toast.error(isAr ? 'حصة العمل مغلقة — افتح الحصة أولًا قبل البيع' : "Ouvrez la session de travail d'abord");
      setSessOpen(true);
      return;
    }
    if (!delivName.trim()) { toast.error(isAr ? 'اسم الزبون مطلوب' : 'Nom du client requis'); return; }
    setSending(true);
    try {
      const r = await apiClient.post('/restaurant/delivery-orders', {
        customer_name: delivName.trim(),
        customer_phone: delivPhone.trim() || null,
        address: delivAddress.trim() || null,
        delivery_fee: Number(String(delivFee).replace(',', '.')) || 0,
        notes: null,
        items: payload().items,
        print_ticket: printTicket,  // p642: تأكيد طلب التوصيل دون طبع وصل المطبخ عند إطفاء الخيار
      });
      toast.success((isAr ? 'سُجّل طلب التوصيل ' : 'Livraison enregistree ') + (r.data.code || ''));
      setCart([]); setSelLine(null); setCustPhone(''); setEditingOrder(null);  // p633
      setDelivOpen(false); setDelivName(''); setDelivPhone(''); setDelivAddress(''); setDelivFee('');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setSending(false); }
  };

  // ─── p633 + p668: طلبات المطبخ بفترات اليوم/الأمس/الأسبوع/الشهر/مخصص ───
  const fetchTodayOrders = useCallback(async (range = orderRange, from = orderFrom, to = orderTo) => {
    setTodayBusy(true);
    try {
      const b = periodBounds(range, from, to);
      const until = new Date(b.end.getTime() - 1);
      const r = await apiClient.get('/restaurant/kitchen-orders?all=1&since=' +
        encodeURIComponent(b.start.toISOString()) + '&until=' + encodeURIComponent(until.toISOString()));
      setTodayOrders(r.data || []);
    } catch (e) {
      toast.error(e?.response?.data?.detail || errText(e) || (isAr ? 'تعذر تحميل الطلبات' : 'Erreur'));
    } finally { setTodayBusy(false); }
  }, [orderRange, orderFrom, orderTo, isAr]);

  // استدعاء طلب مرسل إلى سلة الطلب الحالي للتعديل على أصنافه
  const recallOrder = (o) => {
    if (cart.length > 0 && (!editingOrder || editingOrder.id !== o.id)) {
      if (!window.confirm(isAr ? 'السلة الحالية فيها أصناف غير محفوظة. استدعاء هذا الطلب سيستبدلها — هل تريد المتابعة؟' : 'Remplacer le panier actuel ?')) return;
    }
    const lines = (o.items || []).map(it => {
      const mods = (it.modifiers || []).map(m => ({ group: m.group, option: m.option, price_delta: Number(m.price_delta) || 0, product_id: m.product_id || null, qty: m.qty || 1 }));
      const removed = (it.removed_ingredients || []).map(x => ({ product_id: x.product_id, name: x.name }));
      const delta = mods.reduce((a, m) => a + (Number(m.price_delta) || 0), 0);
      const price = Number(it.unit_price) || 0;
      const base = price - delta;
      const pid = it.product_id || ('noid-' + Math.random().toString(36).slice(2, 8));
      const key = pid + '|' + mods.map(m => m.option).join('+') + '|' + base + '|' + removed.map(x => x.product_id).sort().join('+') + '|' + (it.takeaway ? 'T' : 'N');
      return { key, product_id: it.product_id || null, name: it.product_name, price, qty: Number(it.quantity) || 1, mods, removed, takeaway: !!it.takeaway };
    });
    setCart(lines);
    setSelLine(null);
    setEditingOrder(o);
    setTodayOpen(false);
    toast.success(isAr ? `استُدعي ${o.code} — عدّل ثم اضغط «تحديث الطلب»` : `${o.code} rappelee`);
  };

  const updateOrderItems = async () => {
    if (!editingOrder || sending) return;
    if (!cart.length) { toast.error(isAr ? 'السلة فارغة — لا يمكن إفراغ الطلب' : 'Panier vide'); return; }
    setSending(true);
    try {
      await apiClient.put(`/restaurant/kitchen-orders/${editingOrder.id}/items`, { items: payload().items, reprint: editingOrder.needs_approval ? false : reprintAfterEdit });
      toast.success(editingOrder.needs_approval
        ? (isAr ? `حُدّثت أصناف ${editingOrder.code} — ما زال بانتظار الموافقة ولم يُرسل للمطبخ` : 'Modifié — en attente de validation')
        : (isAr ? `حُدّث الطلب ${editingOrder.code}${reprintAfterEdit ? ' وأُرسل وصل معدّل للمطبخ' : ''}` : 'Commande mise a jour'));
      setCart([]); setSelLine(null); setEditingOrder(null); setReprintAfterEdit(false);
      fetchAll();
      if (typeof fetchTodayOrders === 'function') fetchTodayOrders();
    } catch (e) { toast.error(errText(e)); }
    finally { setSending(false); }
  };

  const changeType = async (kind) => {
    if (!typeFor || todayBusy) return;
    setTodayBusy(true);
    try {
      const body = { type: kind };
      if (kind === 'tables') body.table_id = typeTable;
      if (kind === 'delivery') {
        body.customer_name = typeName.trim();
        body.customer_phone = typePhone.trim() || null;
        body.delivery_fee = Number(String(typeFee).replace(',', '.')) || 0;
      }
      await apiClient.put(`/restaurant/kitchen-orders/${typeFor.id}/type`, body);
      toast.success(isAr ? 'حُوّل الطلب' : 'Commande convertie');
      setTypeFor(null); setTypeTable(''); setTypeName(''); setTypePhone(''); setTypeFee('');
      fetchTodayOrders(); fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setTodayBusy(false); }
  };

  // p640: إلغاء طلب بطلب من الزبون — المدفوع تُعكس فاتورته فتنقص من الحصة المفتوحة
  const cancelOrder = async (o) => {
    if (todayBusy) return;
    const paid = o.payment_status === 'paid' || o.payment_status === 'partial';
    const msg = isAr
      ? `إلغاء الطلب ${o.code} نهائيًا؟${paid ? '\nالطلب مدفوع — ستُعكس فاتورته وينقص المبلغ من مبيعات الحصة ويُسترجع المخزون.' : ''}`
      : `Annuler la commande ${o.code} ?`;
    if (!window.confirm(msg)) return;
    setTodayBusy(true);
    try {
      await apiClient.post(`/restaurant/kitchen-orders/${o.id}/cancel`);
      toast.success(isAr ? `أُلغي الطلب ${o.code}${paid ? ' وعُكست فاتورته' : ''}` : 'Commande annulee');
      fetchTodayOrders(); fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setTodayBusy(false); }
  };

  const orderTypeInfo = (o) => o.source === 'kiosk'
    ? { kind: 'kiosk', label: isAr ? 'كشك' : 'Kiosque', cls: 'bg-fuchsia-600' }
    : o.source === 'qr'  // p643: طلبات QR من هواتف الزبائن — تمييز بلون بنفسجي
    ? { kind: 'qr', label: (isAr ? 'QR طاولة ' : 'QR table ') + (o.table_name || ''), cls: 'bg-violet-600' }
    : o.table_id
    ? { kind: 'tables', label: (isAr ? 'طاولة ' : 'Table ') + (o.table_name || ''), cls: 'bg-amber-500' }
    : (o.source === 'delivery'
      ? { kind: 'delivery', label: isAr ? 'توصيل' : 'Livraison', cls: 'bg-orange-600' }
      : { kind: 'fast', label: isAr ? 'سريع' : 'Rapide', cls: 'bg-sky-600' });
  const orderStatusInfo = (s) => ({
    pending: { label: isAr ? 'قيد الانتظار' : 'En attente', cls: 'bg-amber-500' },
    preparing: { label: isAr ? 'قيد التحضير' : 'En prep.', cls: 'bg-sky-500' },
    served: { label: isAr ? 'مقدَّم' : 'Servie', cls: 'bg-emerald-600' },
    pending_payment: { label: isAr ? 'بانتظار الدفع' : 'Attente paiement', cls: 'bg-orange-500' },
    cancelled: { label: isAr ? 'ملغى' : 'Annulee', cls: 'bg-slate-500' },
  }[s] || { label: s, cls: 'bg-slate-500' });
  // p634: كل الطلبات النشطة قابلة للتعديل — المدفوع منها تُعكس فاتورته وتُصحح تلقائيًا في الخادم
  const isEditableOrder = (o) => ['pending', 'preparing', 'pending_payment'].includes(o.status) && ((o.sale_ids || []).length <= 1);  // p671
  // p644: موافقة الكاشير على طلب QR — يدخل المطبخ (شاشة + طبع) بعد الموافقة فقط
  const approveQr = async (o) => {
    try {
      await apiClient.post(`/restaurant/kitchen-orders/${o.id}/approve`, {});
      toast.success(isAr ? 'وُوفق على الطلب — أُرسل للمطبخ' : 'Approuve — envoye en cuisine');
      fetchTodayOrders();
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };
  const hhmm = (v) => { try { const d = new Date(v); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); } catch (_e) { return ''; } };

  // ─── p633: حصة العمل — فتح وغلق في أي وقت ───
  const fetchSess = useCallback(async () => {
    try { const r = await apiClient.get('/daily-sessions/current'); setSess(r.data || null); }
    catch (_e) { /* صامت */ }
  }, []);
  useEffect(() => { fetchSess(); }, [fetchSess]);

  // p637: إحصائيات الحصة — تُجلب عند فتح حوار الحصة وتوجد حصة مفتوحة
  useEffect(() => {
    if (sessOpen && sess?.id) {
      apiClient.get('/daily-sessions/session-stats')
        .then(r => setSessStats(r.data || null))
        .catch(() => setSessStats(null));
    } else {
      setSessStats(null);
    }
  }, [sessOpen, sess?.id]);  // eslint-disable-line react-hooks/exhaustive-deps

  // p672: اقتراح مبلغ الصندوق المتوقع عند فتح حوار الغلق حتى لا تُغلق الحصة بـ0 دون قصد
  useEffect(() => {
    if (sessOpen && sess?.id && sessStats && sessStats.expected_cash != null) {
      setSessCash(prev => (prev === '' ? String(Number(Number(sessStats.expected_cash).toFixed(2))) : prev));
    }
  }, [sessOpen, sess?.id, sessStats]);

  const openSession = async () => {
    const oc = Number(String(sessCash).replace(',', '.'));
    if (isNaN(oc) || oc < 0) { toast.error(isAr ? 'مبلغ غير صالح' : 'Montant invalide'); return; }
    setSessBusy(true);
    try {
      await apiClient.post('/daily-sessions', { opening_cash: oc, opened_at: new Date().toISOString(), status: 'open' });
      toast.success(isAr ? 'فُتحت حصة العمل' : 'Session ouverte');
      setSessOpen(false); setSessCash('');
      fetchSess(); fetchAll();  // p636: تحديث عدّادات الأصناف السريعة فور فتح الحصة
    } catch (e) { toast.error(errText(e)); }
    finally { setSessBusy(false); }
  };

  const closeSession = async () => {
    const cc = Number(String(sessCash).replace(',', '.'));
    if (isNaN(cc) || cc < 0) { toast.error(isAr ? 'مبلغ غير صالح' : 'Montant invalide'); return; }
    setSessBusy(true);
    try {
      await apiClient.put(`/daily-sessions/${sess.id}/close`, {
        closing_cash: cc, closed_at: new Date().toISOString(),
        notes: sessNotes.trim(), status: 'closed', transfer_to_safe: sessTransfer,
      });
      toast.success(isAr ? 'أُغلقت حصة العمل' : 'Session cloturee');
      setSessOpen(false); setSessCash(''); setSessNotes(''); setSessTransfer(true);
      fetchSess(); fetchAll();  // p636: تصفير عدّادات الأصناف السريعة فور غلق الحصة
    } catch (e) { toast.error(errText(e)); }
    finally { setSessBusy(false); }
  };

  // ─── p633 + p668: تقرير المبيعات بتواريخ يومية دقيقة ───
  const fetchSalesReport = useCallback(async (range, from, to) => {
    setSalesBusy(true);
    try {
      const b = periodBounds(range, from, to);
      const r = await apiClient.get(`/reports/period?start_date=${b.fromKey}&end_date=${b.toKey}`);
      const list = r.data?.sales || [];
      const total = list.reduce((a, s) => a + (Number(s.total) || 0), 0);
      const cash = list.filter(s => s.payment_method === 'cash').reduce((a, s) => a + (Number(s.paid_amount) || 0), 0);
      const credit = list.reduce((a, s) => a + (Number(s.remaining) || 0), 0);
      setSalesData({ list, total, cash, credit, count: list.length, fromKey: b.fromKey, toKey: b.toKey });
    } catch (e) {
      toast.error(e?.response?.data?.detail || errText(e));
    } finally { setSalesBusy(false); }
  }, []);

  useEffect(() => {
    if (!smOpen) return;
    apiClient.get('/restaurant/workers').then(r => {
      const ws = r.data?.workers || r.data || [];
      setSmWorkers(ws.filter(w => w.active !== false));
    }).catch(() => setSmWorkers([]));
  }, [smOpen]);

  const markOldPaidServed = async () => {
    if (todayBusy) return;
    if (!window.confirm(isAr ? 'سيتم تمييز الطلبات المدفوعة الأقدم من ساعتين بحالة «مقدَّم» لإخراجها من شاشة المطبخ. لن تُمس أي فاتورة أو صندوق أو مبلغ. متابعة؟' : 'Marquer les anciennes payées comme servies ?')) return;
    setTodayBusy(true);
    try {
      const r = await apiClient.post('/restaurant/kitchen-orders/mark-served-bulk', { older_than_minutes: 120 });
      toast.success(isAr ? `تم تحديث حالة ${r.data?.modified || 0} طلب قديم دون المساس بمبيعاتك` : `${r.data?.modified || 0} commandes mises à jour`);
      fetchTodayOrders(); fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setTodayBusy(false); }
  };

  const exportMenuItems = (mobile = false) => {
    const close = () => setExportOpen(false);
    const items = [
      [downloadTopCsv, 'الأكثر مبيعًا', 'Top ventes', 'CSV', 'pos-topcsv-btn'],
      [downloadBottomCsv, 'الأقل مبيعًا', 'Flops', 'CSV', 'pos-bottomcsv-btn'],
      [downloadCatCsv, 'مبيعات الفئات', 'Catégories', 'CSV', 'pos-catcsv-btn'],
      [downloadProfitCsv, 'ربحية الأصناف', 'Marges', 'CSV', 'pos-profitcsv-btn'],
      [downloadTopCustCsv, 'أفضل الزبائن', 'Top clients', 'CSV', 'pos-topcust-btn'],
      [downloadTopCustPdf, 'أفضل الزبائن', 'Top clients', 'PDF', 'pos-topcust-pdf-btn'],
      [downloadDormantCsv, 'الزبائن الخامدون', 'Clients dormants', 'CSV', 'pos-dormant-btn'],
      [downloadFreqCsv, 'تكرار الزبائن', 'Fréquence', 'CSV', 'pos-freq-btn'],
      [downloadModCsv, 'الإضافات', 'Modificateurs', 'CSV', 'pos-modcsv-btn'],
    ];
    return (
      <>
        {items.map(([fn, arL, frL, kind, tid], i) => (
          <Button key={tid} variant="ghost" size="sm" className="w-full justify-start"
            data-testid={mobile ? `pos-mob-exp-${i}` : tid}
            onClick={() => { close(); fn(); }}>{kind} — {isAr ? arL : frL}</Button>
        ))}
        <Button variant="outline" size="sm" className="w-full justify-start" onClick={() => { close(); fetchAll(); }} data-testid={mobile ? 'pos-mobile-refresh' : 'pos-export-refresh'}>
          <RefreshCw className="h-4 w-4 ml-1" />{isAr ? 'تحديث' : 'Actualiser'}
        </Button>
      </>
    );
  };

  // p588b: جسم سلة الطلب — مشترك بين شريط الموبايل السفلي ولوحة الديسكتوب اليسرى
  const renderCartBody = (listMaxH) => (
    <>
      {/* p633: شريط وضع التعديل — السلة تحمل طلبًا مُستدعى من طلبات اليوم */}
      {editingOrder && (
        <div className="rounded-lg bg-amber-100 border-2 border-amber-500 text-amber-900 text-xs font-extrabold px-2 py-1.5 flex items-center justify-between mb-1" data-testid="resto-editing-banner">
          <span>{isAr ? `تعديل الطلب ${editingOrder.code}` : `Modification ${editingOrder.code}`}</span>
          <label className="flex items-center gap-1 font-bold text-amber-800 cursor-pointer select-none" data-testid="resto-reprint-toggle">
            <input type="checkbox" className="h-3.5 w-3.5 accent-amber-700" checked={reprintAfterEdit} onChange={e => setReprintAfterEdit(e.target.checked)} />
            {isAr ? 'طبع وصل المطبخ بعد التعديل' : 'Reimprimer ticket cuisine'}
          </label>
          <button className="font-black px-1.5 text-amber-700 hover:text-amber-900" data-testid="resto-editing-cancel"
            onClick={() => { setEditingOrder(null); setCart([]); setSelLine(null); }}>
            ✕ {isAr ? 'إلغاء' : 'Annuler'}
          </button>
        </div>
      )}
      {/* p624: المجموع الكلي للطلب — شريط بارز أعلى السلة؛ p625: الضغط يفتح إعدادات شاشة الزبون */}
      <div role="button" tabIndex={0}
        onClick={() => setCdOpen(true)}
        onKeyDown={(e) => { if (e.key === 'Enter') setCdOpen(true); }}
        title={isAr ? 'إعدادات شاشة الزبون الخلفية — اضغط' : 'Ecran client — cliquer'}
        className="rounded-xl bg-primary text-primary-foreground text-center py-2 mb-1 cursor-pointer select-none hover:brightness-110 transition" data-testid="resto-grand-total">
        <div className="text-[11px] opacity-85 flex items-center justify-center gap-1"><Monitor className="h-3 w-3" />{isAr ? 'المجموع الكلي للطلب' : 'Total de la commande'}</div>
        <div className="text-2xl font-extrabold leading-7" dir="ltr">{fmt(total)} {isAr ? 'دج' : 'DA'}</div>
      </div>
      <div className={`${listMaxH} overflow-y-auto divide-y`}>
        {cart.map(o => (
          <div key={o.key}
            className={`flex items-center gap-1.5 py-1.5 rounded-lg px-1 cursor-pointer ${selLine === o.key ? 'bg-primary/10 ring-1 ring-primary' : ''}`}  // p624: تحديد السطر
            onClick={() => setSelLine(selLine === o.key ? null : o.key)}
            data-testid={`resto-line-${o.product_id}`}>
            <div className="flex-1 min-w-0">
              <p className="font-semibold text-sm truncate">{prodById.get(o.product_id) ? dn(prodById.get(o.product_id)) : o.name}
                {o.takeaway && <span className="mr-1 text-[10px] font-extrabold text-orange-700 bg-orange-100 border border-orange-300 rounded px-1 align-middle" data-testid={`resto-takeaway-chip-${o.product_id}`}>{isAr ? 'سفري' : 'EMPORTER'}</span>}</p>
              {o.mods.length > 0 && <p className="text-sm text-muted-foreground truncate">{o.mods.map(m => (m.product_id && prodById.get(m.product_id)) ? dn(prodById.get(m.product_id)) : m.option).join(' + ')}</p>}
              {(o.removed || []).length > 0 && <p className="text-xs text-red-600 font-semibold truncate" data-testid={`resto-removed-${o.product_id}`}>{isAr ? 'بدون: ' : 'Sans: '}{o.removed.map(x => (x.product_id && prodById.get(x.product_id)) ? dn(prodById.get(x.product_id)) : x.name).join('، ')}</p>}{/* p621 */}
            </div>
            {/* p643: سفري — الصنف يُجهَّز في كيس منفصل ويُطبع في جزء «سفري» بوصل المطبخ */}
            <Button size="sm" variant="ghost" className={`h-8 w-8 p-0 shrink-0 ${o.takeaway ? 'text-white bg-orange-500 hover:bg-orange-600' : 'text-muted-foreground'}`}
              onClick={(e) => { e.stopPropagation(); setTakeaway(o.key, !o.takeaway); }} data-testid={`resto-takeaway-${o.product_id}`}
              title={isAr ? 'سفري — يأخذه الزبون معه (يُفصل في وصل المطبخ)' : 'A emporter'}>
              <ShoppingBag className="h-4 w-4" />
            </Button>
            <Button size="sm" variant="ghost" className="h-8 w-8 p-0 shrink-0" onClick={(e) => { e.stopPropagation(); setDlgFocus(null); openEditLine(o); }} data-testid={`resto-edit-${o.product_id}`}
              title={isAr ? 'تعديل الإضافات والحجم' : 'Modifier les options'}>
              <Pencil className="h-4 w-4" />
            </Button>
            {/* p625: أيقونتا تعديل سريع — إضافات / بدون لهذا السطر مباشرة */}
            <Button size="sm" variant="ghost" className="h-8 w-8 p-0 shrink-0 text-primary" onClick={(e) => { e.stopPropagation(); openOpts('mods', 'mods', o); }} data-testid={`resto-linemods-${o.product_id}`}
              title={isAr ? 'تعديل الإضافات' : 'Modifier les options'}>
              <SlidersHorizontal className="h-4 w-4" />
            </Button>
            <Button size="sm" variant="ghost" className="h-8 w-8 p-0 shrink-0 text-red-600" onClick={(e) => { e.stopPropagation(); openOpts('without', 'without', o); }} data-testid={`resto-linewout-${o.product_id}`}
              title={isAr ? 'تعديل بدون (حذف مكونات)' : 'Retirer des ingredients'}>
              <Ban className="h-4 w-4" />
            </Button>
            <Input
              key={o.key + '|' + o.price}
              defaultValue={o.price}
              inputMode="decimal"
              dir="ltr"
              className="w-[72px] h-8 px-1 text-center font-bold text-sm shrink-0"
              data-testid={`resto-price-${o.product_id}`}
              title={isAr ? 'سعر الوحدة — عدّل ثم Enter' : 'Prix unitaire'}
              onClick={e => e.stopPropagation()}
              onBlur={e => {
                const v = Number(String(e.target.value).replace(',', '.'));
                if (!isNaN(v) && v >= 0 && v !== o.price) setPrice(o.key, v);
                else e.target.value = o.price;
              }}
              onKeyDown={e => { if (e.key === 'Enter') e.target.blur(); }}
            />
            <Button size="sm" variant="outline" className="h-9 w-9 p-0" onClick={(e) => { e.stopPropagation(); setQty(o.key, o.qty - 1); }} data-testid={`resto-minus-${o.product_id}`}>
              {o.qty === 1 ? <Trash2 className="h-4 w-4" /> : <Minus className="h-4 w-4" />}
            </Button>
            {/* p644: الكمية قابلة للكتابة من لوحة المفاتيح إضافة إلى + و− */}
            <Input
              key={o.key + '|qty|' + o.qty}
              defaultValue={o.qty}
              inputMode="numeric"
              dir="ltr"
              className="w-11 h-9 px-1 text-center font-bold text-sm shrink-0"
              data-testid={`resto-qty-${o.product_id}`}
              title={isAr ? 'الكمية — اكتب ثم Enter' : 'Quantite'}
              onClick={e => { e.stopPropagation(); e.target.select(); }}
              onBlur={e => {
                const v = parseInt(String(e.target.value).trim(), 10);
                if (!isNaN(v) && v >= 1 && v !== o.qty) setQty(o.key, v);
                else e.target.value = o.qty;
              }}
              onKeyDown={e => { if (e.key === 'Enter') e.target.blur(); }}
            />
            <Button size="sm" variant="outline" className="h-9 w-9 p-0" onClick={(e) => { e.stopPropagation(); setQty(o.key, o.qty + 1); }} data-testid={`resto-plus-${o.product_id}`}>
              <Plus className="h-4 w-4" />
            </Button>
          </div>
        ))}
      </div>
      {/* p624: وصول سريع — إضافات / بدون للسطر المحدد */}
      {cart.length > 0 && (
        <div className="grid grid-cols-2 gap-2">
          <Button variant="outline" className="min-h-[44px]" onClick={() => openOpts('mods', 'mods')} data-testid="resto-quick-mods">
            {isAr ? 'إضافات' : 'Options'}
          </Button>
          <Button variant="outline" className="min-h-[44px] border-red-300 text-red-600 hover:bg-red-50" onClick={() => openOpts('without', 'without')} data-testid="resto-quick-without">
            {isAr ? 'بدون (حذف مكونات)' : 'Sans (retirer)'}
          </Button>
        </div>
      )}
      <Input
        value={custPhone}
        onChange={e => setCustPhone(e.target.value)}
        placeholder={isAr ? 'هاتف الزبون (اختياري — لنقاط الولاء)' : 'Tel client (fidelite)'}
        className="text-center"
        data-testid="resto-cust-phone"
        inputMode="tel"
      />
      {/* p642: طباعة الوصل عند تأكيد الطلب/الدفع — اختيارية (وصل المطبخ + وصل الكاشير) */}
      <label className="flex items-center gap-2 text-xs font-bold text-muted-foreground select-none cursor-pointer border rounded-lg px-2 py-1.5 bg-background">
        <input type="checkbox" checked={printTicket} onChange={e => setPrintTicket(e.target.checked)} className="h-4 w-4" data-testid="resto-print-ticket" />
        {isAr ? 'طباعة الوصل عند تأكيد الطلب والدفع — أطفئها للتأكيد دون طباعة' : 'Imprimer le ticket a la confirmation (commande + paiement)'}
      </label>
      <div className="flex gap-2">
        {editingOrder ? (
          <Button className="w-full min-h-[52px] text-base bg-amber-600 hover:bg-amber-700 text-white" disabled={sending || !cart.length}
            onClick={updateOrderItems} data-testid="resto-update-order">
            <Send className="h-5 w-5 ml-1" />{isAr ? `تحديث الطلب ${editingOrder.code} — ${count} صنف — ${fmt(total)} دج` : `Maj ${editingOrder.code} — ${fmt(total)}`}
          </Button>
        ) : mode === 'delivery' ? (
          <Button className="w-full min-h-[52px] text-base bg-orange-600 hover:bg-orange-700 text-white" disabled={sending}
            onClick={() => setDelivOpen(true)} data-testid="resto-send-delivery">
            <Truck className="h-5 w-5 ml-1" />{isAr ? `إرسال طلب التوصيل — ${count} صنف — ${fmt(total)} دج` : `Livraison — ${fmt(total)}`}
          </Button>
        ) : mode === 'fast' ? (
          <>
            <Button className="flex-1 min-h-[52px] text-base" disabled={sending} onClick={sendAndPay} data-testid="resto-send-pay">
              <Banknote className="h-5 w-5 ml-1" />{isAr ? `دفع كاش — ${fmt(total)} دج` : `Cash — ${fmt(total)}`}
            </Button>
            <Button variant="outline" className="flex-1 min-h-[52px] text-base" disabled={sending} onClick={sendToKitchen} data-testid="resto-send-only">
              <Send className="h-5 w-5 ml-1" />{isAr ? 'للمطبخ فقط' : 'Cuisine'}
            </Button>
          </>
        ) : (
          <Button className="w-full min-h-[52px] text-base" disabled={sending || !selTable} onClick={sendToKitchen} data-testid="resto-send">
            <Send className="h-5 w-5 ml-1" />
            {selTable
              ? (isAr ? `إرسال لطاولة ${selTable.name} — ${count} صنف — ${fmt(total)} دج` : `Table ${selTable.name} — ${fmt(total)}`)
              : (isAr ? 'اختر طاولة من الأعلى' : 'Choisissez une table')}
          </Button>
        )}
      </div>
      {mode === 'fast' && payMode === 'prepaid' && (
        <p className="text-[11px] text-center text-amber-700">{isAr ? 'نمط الدفع المسبق مفعّل — «للمطبخ فقط» يبقى بانتظار الدفع' : 'Paiement anticipe actif'}</p>
      )}
    </>
  );

  // p668: وجبة موظف من قائمة العمال — خصم المخزون وخصم القيمة من رصيد الأجر
  const sendStaffMeal = async () => {
    if (!smWorkerId) { toast.error(isAr ? 'اختر اسم العامل أو الموظف من القائمة' : 'Choisissez un employé'); return; }
    if (!smProduct) { toast.error(isAr ? 'اختر الصنف أولًا' : 'Choisir un article'); return; }
    const q = Number(String(smQty).replace(',', '.'));
    if (!Number.isFinite(q) || q <= 0) { toast.error(isAr ? 'الكمية غير صحيحة' : 'Quantite invalide'); return; }
    setSmBusy(true);
    try {
      const r = await apiClient.post('/production/staff-meal', {
        product_id: smProduct, quantity: q, worker_id: smWorkerId,
        employee_name: smWorkers.find(w => w.id === smWorkerId)?.name || '', note: smNote.trim(),
      });
      toast.success((isAr ? 'سُجّلت الوجبة وخُصم من الراتب: ' : 'Repas enregistré, déduction : ') +
        fmt(r.data?.deduction_amount || 0) + ' ' + (isAr ? 'دج' : 'DA'));
      setSmOpen(false); setSmProduct(''); setSmQty('1'); setSmWorkerId(''); setSmNote('');
    } catch (e) { toast.error(errText(e)); }
    finally { setSmBusy(false); }
  };

  return (
    <Layout>
      <div className="p-3 space-y-3 pb-32 max-w-full" dir={isAr ? 'rtl' : 'ltr'} data-testid="resto-pos-page">
        {qrPending > 0 && (
          <div className="rounded-xl border-2 border-violet-300 bg-violet-50 p-3 flex items-center justify-between gap-2 flex-wrap" data-testid="pos-pending-approval-banner">
            <div className="text-sm font-bold text-violet-900">
              {isAr ? `لديك ${qrPending} طلب (كشك / QR) بانتظار الموافقة — لا يدخل للمطبخ قبل موافقتك` : `${qrPending} commande(s) en attente d'approbation`}
            </div>
            <Button size="sm" className="bg-violet-600 hover:bg-violet-700 text-white font-bold min-h-[40px]" onClick={() => { setTodayOpen(true); fetchTodayOrders(); }} data-testid="pos-open-approval-queue">
              {isAr ? 'فتح قائمة الطلبات للموافقة / الإلغاء / التعديل' : 'Approuver / Modifier / Annuler'}
            </Button>
          </div>
        )}
        {/* header */}
        <div className="flex items-center justify-between flex-wrap gap-2">
          <h1 className="text-xl font-bold flex items-center gap-2">
            <UtensilsCrossed className="h-6 w-6" />{isAr ? 'POS المطعم' : 'POS Restaurant'}
            {/* p625: التاريخ والوقت مثل شريط مهام ويندوز */}
            <LiveClock />
          </h1>
          {/* p628: البحث الفوري مضغوط بجانب العنوان */}
          <div className="relative w-full sm:w-56 md:w-64 max-w-full">
            <Search className="absolute right-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-muted-foreground" />
            <Input value={search} onChange={e => setSearch(e.target.value)} className="pr-8 h-9 text-sm"
              placeholder={isAr ? 'بحث فوري عن صنف...' : 'Recherche...'} data-testid="resto-search" />
          </div>
          {/* p478: أدوات الموبايل فقط — شريط الديسكتوب الأصلي محفوظ تحت lg */}
          <div className="lg:hidden flex flex-wrap items-center gap-1.5 relative w-full z-30">
            <div className="flex border rounded-lg overflow-hidden" data-testid="pos-mobile-mode">
              <button onClick={() => setMode('tables')} data-testid="pos-mobile-mode-tables"
                className={`px-3 py-2 text-xs font-semibold min-h-[44px] ${mode === 'tables' ? 'bg-primary text-primary-foreground' : 'bg-background'}`}>
                {isAr ? 'طاولات' : 'Tables'}
              </button>
              <button onClick={() => { setMode('fast'); setSelTable(null); }} data-testid="pos-mobile-mode-fast"
                className={`px-3 py-2 text-xs font-semibold min-h-[44px] ${mode === 'fast' ? 'bg-primary text-primary-foreground' : 'bg-background'}`}>
                {isAr ? 'سريع' : 'Rapide'}
              </button>
              <button onClick={() => { setMode('delivery'); setSelTable(null); }} data-testid="pos-mobile-mode-delivery"
                className={`px-3 py-2 text-xs font-semibold min-h-[44px] ${mode === 'delivery' ? 'bg-orange-600 text-white' : 'bg-background'}`}>
                {isAr ? 'توصيل' : 'Livr.'}
              </button>
            </div>
            <Button variant="outline" size="sm" className="min-h-[44px]" onClick={() => { setOpsOpen(true); fetchOps(); }} data-testid="pos-mobile-daily-ops-btn">
              <Wallet className="h-4 w-4" />
            </Button>
            {/* p633: طلبات اليوم + الحصة + المبيعات (موبايل) */}
            <Button variant="outline" size="sm" className="min-h-[44px] relative" onClick={() => { setTodayOpen(true); fetchTodayOrders(); }} data-testid="pos-mobile-today-btn"
              title={isAr ? 'طلبات اليوم' : 'Commandes'}>
              <ClipboardList className="h-4 w-4" />
              {qrPending > 0 && (
                <span className="absolute -top-2 -left-2 min-w-[20px] h-5 px-1 rounded-full bg-violet-600 text-white text-[11px] font-black flex items-center justify-center animate-pulse">{qrPending}</span>
              )}
            </Button>
            <Button variant="outline" size="sm" className={`min-h-[44px] ${sess ? 'text-emerald-700 border-emerald-400' : ''}`} data-testid="pos-mobile-session-btn"
              title={isAr ? 'حصة العمل' : 'Session'}
              onClick={() => { fetchSess(); setSessCash(''); setSessNotes(''); setSessOpen(true); }}>
              <Clock className="h-4 w-4" />
            </Button>
            <Button variant="outline" size="sm" className="min-h-[44px]" onClick={() => navigate('/daily-sessions?tab=all-sessions&status=all')} data-testid="pos-mobile-shifts-btn"
              title={isAr ? 'سجل الحصص المغلقة والمفتوحة' : 'Historique des sessions'}>
              <History className="h-4 w-4" />
            </Button>
            <Button variant="outline" size="sm" className="min-h-[44px]" onClick={() => { setSalesOpen(true); fetchSalesReport(salesRange, salesFrom, salesTo); }} data-testid="pos-mobile-sales-btn"
              title={isAr ? 'تقرير المبيعات' : 'Ventes'}>
              <BarChart3 className="h-4 w-4" />
            </Button>
            <Button variant="outline" size="sm" className="min-h-[44px]" onClick={() => setExportOpen(!exportOpen)} data-testid="pos-export-menu-btn">
              {isAr ? 'تصدير ▾' : 'Export ▾'}
            </Button>
            {exportOpen && (
              <>
                                <div className="absolute top-12 left-0 z-30 w-56 max-h-[70vh] overflow-y-auto rounded-lg border bg-background p-2 shadow-lg space-y-1" data-testid="pos-export-menu-mob">
                  {exportMenuItems(true)}
                </div>
              </>
            )}
          </div>
          <div className="hidden lg:flex flex-wrap items-center gap-2">  {/* p642: صفّان أفقيان — التفاف بدل السحب يمينًا/يسارًا */}
            <div className="flex border rounded-lg overflow-hidden" data-testid="resto-mode">
              <button onClick={() => setMode('tables')} data-testid="resto-mode-tables"
                className={`px-4 py-2 text-sm font-semibold min-h-[44px] ${mode === 'tables' ? 'bg-primary text-primary-foreground' : 'bg-background'}`}>
                {isAr ? 'طاولات' : 'Tables'}
              </button>
              <button onClick={() => { setMode('fast'); setSelTable(null); }} data-testid="resto-mode-fast"
                className={`px-4 py-2 text-sm font-semibold min-h-[44px] flex items-center gap-1 ${mode === 'fast' ? 'bg-primary text-primary-foreground' : 'bg-background'}`}>
                <Zap className="h-4 w-4" />{isAr ? 'سريع' : 'Rapide'}
              </button>
              <button onClick={() => { setMode('delivery'); setSelTable(null); }} data-testid="resto-mode-delivery"
                className={`px-4 py-2 text-sm font-semibold min-h-[44px] flex items-center gap-1 ${mode === 'delivery' ? 'bg-orange-600 text-white' : 'bg-background hover:bg-accent'}`}>
                <Truck className="h-4 w-4" />{isAr ? 'توصيل' : 'Livraison'}
              </button>
            </div>
            <div className="relative z-30">
              <Button variant="outline" size="sm" className="min-h-[44px] font-bold" onClick={() => setExportOpen(!exportOpen)} data-testid="pos-export-desktop-btn">
                {isAr ? 'تصدير ▾' : 'Export ▾'}
              </Button>
              {exportOpen && (
                <>
                                    <div className="absolute top-12 left-0 z-30 w-56 rounded-lg border bg-background p-2 shadow-lg space-y-1" data-testid="pos-export-menu">
                    {exportMenuItems(false)}
                  </div>
                </>
              )}
            </div>
            <Button variant="outline" size="sm" className="min-h-[44px] font-bold" onClick={() => { setOpsOpen(true); fetchOps(); }} data-testid="resto-daily-ops-btn">
              <Wallet className="h-4 w-4 ml-1" />{isAr ? 'اليومية' : 'Journal'}
            </Button>
            {/* p633: طلبات اليوم + حصة العمل + تقرير المبيعات */}
            <Button variant="outline" size="sm" className={`min-h-[44px] font-bold relative ${qrPending ? 'border-violet-500 text-violet-700 bg-violet-50/60' : ''}`} onClick={() => { setTodayOpen(true); fetchTodayOrders(); }} data-testid="pos-today-orders-btn">
              <ClipboardList className="h-4 w-4 ml-1" />{isAr ? 'طلبات المطبخ' : 'Commandes'}
              {qrPending > 0 && (
                <span className="absolute -top-2 -left-2 min-w-[20px] h-5 px-1 rounded-full bg-violet-600 text-white text-[11px] font-black flex items-center justify-center animate-pulse" data-testid="qr-pending-badge">{qrPending}</span>
              )}
            </Button>
            <Button variant="outline" size="sm" data-testid="pos-session-btn"
              className={`min-h-[44px] font-bold ${sess ? 'text-emerald-700 border-emerald-400 bg-emerald-50/60' : ''}`}
              onClick={() => { fetchSess(); setSessCash(''); setSessNotes(''); setSessOpen(true); }}>
              <Clock className="h-4 w-4 ml-1" />{sess ? (isAr ? 'الحصة مفتوحة' : 'Session ouverte') : (isAr ? 'فتح حصة' : 'Session')}
            </Button>
            <Button variant="outline" size="sm" className="min-h-[44px] font-bold" onClick={() => navigate('/daily-sessions?tab=all-sessions&status=all')} data-testid="pos-shifts-history-btn">
              <History className="h-4 w-4 ml-1" />{isAr ? 'سجل الحصص' : 'Les sessions'}
            </Button>
            <Button variant="outline" size="sm" className="min-h-[44px] font-bold" onClick={() => { setSalesOpen(true); fetchSalesReport(salesRange, salesFrom, salesTo); }} data-testid="pos-sales-report-btn">
              <BarChart3 className="h-4 w-4 ml-1" />{isAr ? 'المبيعات' : 'Ventes'}
            </Button>
            <Button variant="outline" size="sm" onClick={fetchAll} data-testid="resto-refresh"><RefreshCw className="h-4 w-4" /></Button>
            {/* p625: أزرار وصول سريع جديدة */}
            <Button variant="outline" size="sm" className="min-h-[44px]" onClick={() => navigate('/extras-manager')} data-testid="pos-extras-btn"
              title={isAr ? 'الإضافات والمحذوفات' : 'Extras'}>
              <ListPlus className="h-4 w-4 ml-1" />{isAr ? 'الإضافات' : 'Extras'}
            </Button>
            <Button variant="outline" size="sm" className="min-h-[44px]" onClick={() => navigate('/purchases')} data-testid="pos-purchase-btn"
              title={isAr ? 'شراء جديد' : 'Nouvel achat'}>
              <ShoppingCart className="h-4 w-4 ml-1" />{isAr ? 'مشتريات' : 'Achats'}
            </Button>
            <Button variant="outline" size="sm" className="min-h-[44px]" onClick={() => navigate('/costs?section=workers')} data-testid="pos-workers-btn"
              title={isAr ? 'العمال والأجور' : 'Ouvriers'}>
              <Users className="h-4 w-4 ml-1" />{isAr ? 'العمال' : 'Ouvriers'}
            </Button>
            <Button variant="outline" size="sm" className="min-h-[44px]" data-testid="pos-staff-meal-btn"
              title={isAr ? 'تسجيل وجبة موظف (خصم من الراتب)' : 'Repas employe'}
              onClick={() => { setSmProduct(''); setSmQty('1'); setSmWorkerId(''); setSmNote(''); setSmOpen(true); }}>
              <UtensilsCrossed className="h-4 w-4 ml-1" />{isAr ? 'وجبة موظف' : 'Repas'}
            </Button>
            <Button variant="outline" size="sm" className="text-red-600 border-red-300 hover:bg-red-50" data-testid="pos-clear-cart"
              title={isAr ? 'مسح الفاتورة الحالية' : 'Effacer la facture'}
              onClick={() => {
                if (!cart.length) { toast(isAr ? 'السلة فارغة أصلًا' : 'Panier deja vide'); return; }
                if (window.confirm(isAr ? 'مسح كل أصناف الفاتورة الحالية؟' : 'Vider toute la facture ?')) {
                  setCart([]); setSelLine(null); setCustPhone(''); setEditingOrder(null);  // p633
                  toast.success(isAr ? 'مُسحت الفاتورة' : 'Facture videe');
                }
              }}>
              <Eraser className="h-4 w-4" />
            </Button>
          </div>
        </div>

        {/* p588b: مبيعات اليوم حسب العائلة — عدد الأصناف المباعة + المبلغ المتحصل */}
        {famStats.length > 0 && (
          <div className="flex gap-2 overflow-x-auto pb-1" data-testid="resto-family-stats">
            {famStats.map(st => (
              <button key={st.family} onClick={() => setFam(fam === st.family ? '' : st.family)}
                data-testid={`resto-famstat-${st.family}`}
                title={isAr ? 'مبيعات اليوم — اضغط لتصفية الأصناف' : 'Ventes du jour'}
                className={`shrink-0 flex items-center gap-2 rounded-xl border-2 px-2.5 py-1.5 transition-all ${fam === st.family ? 'border-primary bg-primary/10' : 'bg-card'}`}>
                {familyImgs[st.family] ? (
                  <img src={familyImgs[st.family]} alt="" className="h-9 w-9 rounded-full object-cover border" loading="lazy" />
                ) : (
                  <span className="h-9 w-9 rounded-full bg-muted flex items-center justify-center"><UtensilsCrossed className="h-4 w-4 text-muted-foreground/50" /></span>
                )}
                <span>
                  <span className="block text-xs font-bold leading-tight">{(isAr && st.family_ar) ? st.family_ar : st.family}</span>
                  <span className="block text-[11px] text-muted-foreground leading-tight">{st.qty} {isAr ? 'مبيع' : 'vendus'}</span>
                  <span className="block text-xs font-bold text-emerald-600 leading-tight" dir="ltr">{fmt(st.amount)} {isAr ? 'دج' : 'DA'}</span>
                </span>
              </button>
            ))}
          </div>
        )}

        {/* p558: لوحة العمليات اليومية */}
        {opsOpen && (
          <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-3" onClick={() => setOpsOpen(false)} data-testid="daily-ops-overlay">
            <div className="bg-background rounded-2xl border shadow-2xl w-full max-w-2xl max-h-[92vh] overflow-y-auto p-4 space-y-4" onClick={e => e.stopPropagation()} data-testid="daily-ops-panel">
              <div className="flex items-center justify-between">
                <h2 className="text-xl font-black flex items-center gap-2"><Wallet className="h-5 w-5" />{isAr ? 'العمليات اليومية' : 'Operations du jour'}</h2>
                <Button variant="ghost" size="sm" onClick={() => setOpsOpen(false)} data-testid="daily-ops-close">✕</Button>
              </div>

              {/* بطاقات الملخص */}
              <div className="grid grid-cols-3 gap-2">
                <div className="rounded-xl border-2 border-emerald-500/50 bg-emerald-50/60 dark:bg-emerald-950/30 p-3 text-center" data-testid="daily-ops-income">
                  <TrendingUp className="h-5 w-5 mx-auto text-emerald-600" />
                  <div className="text-[11px] font-bold text-muted-foreground mt-1">{isAr ? 'المدخول اليومي' : 'Recette'}</div>
                  <div className="text-lg font-black text-emerald-700 dark:text-emerald-400">{fmt(ops?.income || 0)}</div>
                  <div className="text-[10px] text-muted-foreground">{ops?.orders || 0} {isAr ? 'طلب' : 'cmd'}</div>
                </div>
                <div className="rounded-xl border-2 border-red-500/50 bg-red-50/60 dark:bg-red-950/30 p-3 text-center" data-testid="daily-ops-out">
                  <TrendingDown className="h-5 w-5 mx-auto text-red-600" />
                  <div className="text-[11px] font-bold text-muted-foreground mt-1">{isAr ? 'المخروج اليومي' : 'Sorties'}</div>
                  <div className="text-lg font-black text-red-700 dark:text-red-400">{fmt(ops?.out_total || 0)}</div>
                  <div className="text-[10px] text-muted-foreground">{isAr ? `مصاريف ${fmt(ops?.expenses_total || 0)} + مشتريات ${fmt(ops?.purchases_paid || 0)}` : `dep. ${fmt(ops?.expenses_total || 0)} + achats ${fmt(ops?.purchases_paid || 0)}`}</div>
                  {(ops?.wages_today || 0) > 0 && (
                    <div className="text-[10px] font-bold text-orange-600 mt-0.5" data-testid="daily-ops-wages-line">
                      {isAr ? `+ أجور عمال ${fmt(ops.wages_today)}` : `+ salaires ${fmt(ops.wages_today)}`}
                    </div>
                  )}
                </div>
                <div className={`rounded-xl border-2 p-3 text-center ${(ops?.net || 0) >= 0 ? 'border-primary/60 bg-primary/5' : 'border-orange-500/60 bg-orange-50/60'}`} data-testid="daily-ops-net">
                  <Scale className="h-5 w-5 mx-auto text-primary" />
                  <div className="text-[11px] font-bold text-muted-foreground mt-1">{isAr ? 'صافي اليوم' : 'Net'}</div>
                  <div className={`text-lg font-black ${(ops?.net || 0) >= 0 ? 'text-primary' : 'text-orange-600'}`}>{fmt(ops?.net || 0)}</div>
                  <div className="text-[10px] text-muted-foreground">{isAr ? 'مدخول − مخروج' : 'entrees - sorties'}</div>
                </div>
              </div>

              {/* p597: أجور عمال الحاضرين اليوم — تُخصم تلقائيًا من صافي اليوم */}
              {(ops?.wages_today || 0) > 0 && (
                <div className="rounded-xl border border-orange-500/40 bg-orange-50/40 dark:bg-orange-950/20 p-3" data-testid="daily-ops-wages">
                  <div className="flex items-center justify-between mb-1.5">
                    <div className="text-sm font-bold">{isAr ? 'أجور عمال اليوم (حضور) — تُخصم تلقائيًا' : 'Salaires du jour'}</div>
                    <span className="font-black text-orange-600" dir="ltr">-{fmt(ops.wages_today)}</span>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {(ops?.wages_workers || []).map(w => (
                      <span key={w.worker_id} className="px-2 py-1 rounded-full bg-background border text-[11px] font-semibold" data-testid={`daily-ops-wage-${w.worker_id}`}>
                        {w.name} — {fmt(w.daily_wage)}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              <div className="rounded-xl border p-3 space-y-3" data-testid="daily-ops-quick">
                <div className="text-base font-black">{isAr ? 'تسجيل الهدر / الهالك — المنتجات النهائية المتبقية' : 'Enregistrer la perte — produits finis restants'}</div>
                <p className="text-xs text-muted-foreground">{isAr ? 'ابحث عن المنتج ثم حدّد الخانة وأدخل الكمية المتبقية التالفة. كل الأصناف المحددة تُسجَّل دفعة واحدة وتُخصم من المخزون.' : 'Recherchez, cochez les produits et saisissez les quantités perdues.'}</p>
                <div className="relative">
                  <Search className="absolute right-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                  <Input value={wasteSearch} onChange={e => setWasteSearch(e.target.value)} className="pr-9 h-11"
                    placeholder={isAr ? 'خانة بحث عن المنتج النهائي…' : 'Rechercher un produit fini…'} data-testid="waste-product-search" />
                </div>
                <div className="rounded-xl border divide-y max-h-72 overflow-y-auto" data-testid="waste-product-list">
                  {wasteProducts.length === 0 && <p className="text-sm text-muted-foreground text-center py-5">{isAr ? 'لا منتجات مطابقة متوفرة في المخزون' : 'Aucun produit trouvé'}</p>}
                  {wasteProducts.map(p => {
                    const checked = Object.prototype.hasOwnProperty.call(wasteSel, p.id);
                    return (
                      <div key={p.id} className={`flex items-center gap-2 p-2.5 ${checked ? 'bg-red-50/70' : ''}`} data-testid={`waste-product-row-${p.id}`}>
                        <input type="checkbox" checked={checked} onChange={() => toggleWasteProduct(p.id)}
                          className="h-5 w-5 accent-red-600 shrink-0" data-testid={`waste-check-${p.id}`} />
                        <button type="button" className="text-right flex-1 font-bold text-sm" onClick={() => toggleWasteProduct(p.id)}>
                          {dn(p)} <span className="text-xs font-normal text-muted-foreground">({isAr ? 'المتوفر' : 'stock'}: {p.quantity})</span>
                        </button>
                        {checked && (
                          <Input type="number" min="0" step="any" max={p.quantity} value={wasteSel[p.id]}
                            onChange={e => setWasteSel(prev => ({ ...prev, [p.id]: e.target.value }))}
                            className="w-24 h-9 text-center font-bold" dir="ltr" data-testid={`waste-qty-${p.id}`} />
                        )}
                      </div>
                    );
                  })}
                </div>
                <Input value={wasteNote} onChange={e => setWasteNote(e.target.value)}
                  placeholder={isAr ? 'سبب الهدر أو ملاحظة نهاية العمل (اختياري)' : 'Cause / note (optionnel)'} data-testid="waste-note" />
                <Button onClick={addSelectedWaste} disabled={opsBusy || Object.keys(wasteSel).length === 0}
                  className="w-full min-h-[48px] font-black bg-red-600 hover:bg-red-700 text-white" data-testid="waste-register-btn">
                  {isAr ? `تسجيل الهدر (${Object.keys(wasteSel).length} أصناف)` : 'Enregistrer la perte'}
                </Button>
              </div>

              <div className="rounded-xl border p-3" data-testid="daily-ops-list">
                <div className="flex items-center justify-between mb-2">
                  <div className="text-sm font-bold">{isAr ? 'الهدر والهالك المسجّل اليوم' : 'Pertes du jour'}</div>
                  <Button variant="ghost" size="sm" onClick={fetchOps} data-testid="daily-ops-refresh"><RefreshCw className="h-4 w-4" /></Button>
                </div>
                {wasteLog.length === 0 ? (
                  <p className="text-xs text-muted-foreground text-center py-3">{isAr ? 'لا هدر مسجّل اليوم' : "Aucune perte aujourd'hui"}</p>
                ) : (
                  <div className="space-y-1 max-h-56 overflow-y-auto">
                    {wasteLog.map(w => (
                      <div key={w.id} className="flex items-center justify-between gap-2 border-b last:border-0 py-1.5 text-xs">
                        <div><b>{w.product_name}</b> × {w.quantity}<div className="text-[10px] text-muted-foreground">{w.reason}</div></div>
                        <span className="font-bold text-red-600" dir="ltr">{fmt(w.total_cost)} دج</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </div>
        )}

        {/* table strip (tables mode) */}
        {mode === 'tables' && (
          <div className="flex gap-2 overflow-x-auto pb-1" data-testid="resto-tables-strip">
            {tables.map(t => {
              const occ = !!t.active_order_id;
              const sel = selTable?.id === t.id;
              return (
                <button key={t.id} data-testid={`resto-table-${t.id}`}
                  onClick={() => setSelTable(sel ? null : t)}
                  className={`shrink-0 min-w-[72px] min-h-[46px] rounded-lg border-2 px-2 py-1 text-center transition-all ${  /* p628: طاولات مضغوطة */
                    sel ? 'border-primary bg-primary/10' : occ ? 'border-amber-500 bg-amber-50/60' : 'border-emerald-500/50'}`}>
                  <div className="font-bold text-sm">{t.name}</div>
                  <div className={`text-xs ${occ ? 'text-amber-700' : 'text-emerald-700'}`}>
                    {occ ? (isAr ? 'مشغولة' : 'Occ.') : (isAr ? 'فارغة' : 'Libre')}
                  </div>
                </button>
              );
            })}
          </div>
        )}
        {mode === 'tables' && selTable && tableOrder(selTable) && (
          <Button variant="outline" size="sm" className="w-full" data-testid="resto-bill-open"
            onClick={() => setBill(tableOrder(selTable))}>
            <ReceiptText className="h-4 w-4 ml-1" />
            {isAr ? `فاتورة ${selTable.name} — ${fmt((tableOrder(selTable) || {}).final_total ?? (tableOrder(selTable) || {}).total)} دج` : 'Facture'}
          </Button>
        )}

        {/* p628: البحث الفوري انتقل إلى الشريط العلوي بجانب العنوان */}
        {/* p644: شريط أيقونات الأكثر مبيعًا حُذف بطلب المالك */}
        <div className="flex flex-wrap items-center gap-2 pb-1" data-testid="resto-families">  {/* p637+p642: كل العائلات ظاهرة بلا سحب — التفاف، مع تكبير الأيقونات والخط للوضوح */}
          <button onClick={() => setFam('')} data-testid="resto-fam-all"
            className={`px-3 py-1.5 rounded-full text-sm font-extrabold border-2 ${!fam ? 'bg-primary text-primary-foreground border-primary' : 'border-slate-400'}`}>
            {isAr ? 'الكل' : 'Tout'}
          </button>
          {visibleFamilies.map(f => (
            <button key={f} onClick={() => setFam(fam === f ? '' : f)} data-testid={`resto-fam-${f}`}
              style={fam === f ? {} : { borderColor: famColor(f), color: famColor(f) }}  // p625: لون مميز لكل عائلة
              className={`flex items-center gap-2 px-3 py-1.5 rounded-full text-sm font-extrabold border-2 ${fam === f ? 'bg-primary text-primary-foreground border-primary' : ''}`}>
              {familyImgs[f]
                ? <img src={familyImgs[f]} alt="" className="h-8 w-8 rounded-full object-cover border" loading="lazy" />
                : <span className="h-4 w-4 rounded-full inline-block shrink-0" style={{ background: famColor(f) }} />}  {/* p625: نقطة ملونة عند غياب الصورة */}
              {(isAr && familyAr[f]) ? familyAr[f] : f}
            </button>
          ))}
          {/* p642: تحديد العائلات المسموح ظهورها في POS */}
          <button onClick={() => { setVisSel(Object.fromEntries(families.map(f => [f, !visFamIds.length || visFamIds.includes(famIdOf[f])]))); setVisDlgOpen(true); }}
            data-testid="resto-fam-vis-btn" title={isAr ? 'تحديد العائلات الظاهرة في POS' : 'Familles visibles dans le POS'}
            className="flex items-center justify-center h-9 w-9 rounded-full border-2 border-slate-400 text-muted-foreground hover:bg-accent active:scale-95 transition-transform">
            <SlidersHorizontal className="h-4 w-4" />
          </button>
        </div>

        {/* p588b: ديسكتوب — المنتجات يمينًا ولوحة الطلب الحالي يسارًا */}
        <div className="lg:flex lg:items-start gap-3">
        <div className="flex-1 min-w-0">
        {/* products grid — p561: بطاقة واحدة لكل منتج (الأحجام تُدمج)، أيقونات أصغر وخط أكبر */}
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-2" data-testid="resto-grid">  {/* p627: 4 أصناف أفقيًا بطلب المالك */}
          {dishGroups.map((g) => (
            <button key={g.base} data-testid={`resto-item-${g.variants[0].id}`}
              onClick={() => {
                const needDlg = g.variants.length > 1 || (g.variants[0].modifier_groups || []).length > 0 || (g.variants[0].removable_ingredients || []).length > 0;  // p621
                if (needDlg) { setModFor(g); setSelVar(g.variants[0]); setModSel({}); setCustPrice(''); setRemSel([]); }  // p621
                else addDish(g.variants[0]);
              }}
              className={`relative rounded-xl border-2 overflow-hidden text-right active:scale-95 transition-transform min-h-[88px] flex flex-col ${famPal(g)[0]}`}>  {/* p646: بلا صور — بلاطة ملوّنة حسب العائلة */}
              {g.top && (
                <span className="absolute top-1 right-1 bg-orange-500 text-white rounded-full p-1" title={isAr ? 'الأكثر مبيعًا' : 'Top'}>
                  <Flame className="h-3 w-3" />
                </span>
              )}
              {g.variants.length > 1 && (
                <span className="absolute top-1 left-1 bg-black/70 text-white rounded-md px-1.5 py-0.5 text-[10px] font-bold" dir="ltr">
                  {g.variants.map(v => { const m = (dn(v)).match(SIZE_RE);  /* p602 */ return m && (m[1] || m[2] || m[3]); }).filter(Boolean).join('/')}
                </span>
              )}
              <div className={`p-2 ${(g.variants.length > 1 || g.top) ? 'pt-6' : ''} flex-1 flex flex-col justify-between gap-1`}>  {/* p646: مسافة تفادي شارة الأحجام/الأكثر مبيعًا */}
                <div className={`text-lg font-black leading-snug line-clamp-2 ${famPal(g)[1]}`}>{g.base}</div>  {/* p646: اسم كبير واضح */}
                <div className={`font-black text-base ${famPal(g)[2]}`}>
                  {g.variants.length > 1
                    ? `${fmt(g.variants[0].retail_price)}+`
                    : fmt(g.variants[0].retail_price)}
                </div>
              </div>
            </button>
          ))}
        </div>
        {dishGroups.length === 0 && (
          <p className="text-center text-muted-foreground py-8" data-testid="resto-empty">{isAr ? 'لا أصناف مطابقة' : 'Aucun article'}</p>
        )}
        </div>

        {/* p588b: لوحة الطلب الحالي — دائمة على يسار الديسكتوب */}
        <div className="hidden lg:block w-[30rem] xl:w-[36rem] shrink-0 sticky top-24" data-testid="resto-cart-panel">  {/* p628: توسيع أكثر بطلب المالك */}
          <div className="bg-card border rounded-2xl shadow-sm p-3 space-y-2">
            <div className="flex items-center justify-between">
              <h2 className="font-bold text-sm flex items-center gap-1.5"><ReceiptText className="h-4 w-4" />{isAr ? 'الطلب الحالي' : 'Commande'}</h2>
              {cart.length > 0 && <span className="text-xs font-bold text-primary" dir="ltr">{count} · {fmt(total)} {isAr ? 'دج' : 'DA'}</span>}
            </div>
            {reqSess && !sess && (
              <button onClick={() => { fetchSess(); setSessCash(''); setSessOpen(true); }} data-testid="resto-no-session-banner"
                className="w-full rounded-lg border-2 border-amber-500/60 bg-amber-50 dark:bg-amber-950/40 px-3 py-2 text-center text-xs font-black text-amber-700 dark:text-amber-400">
                {isAr ? 'حصة العمل مغلقة — لا يمكن البيع · اضغط هنا لفتح حصة' : 'Session fermee — vente bloquee'}
              </button>
            )}
            {cart.length === 0 ? (
              <p className="text-center text-muted-foreground text-sm py-8" data-testid="resto-cart-empty">{isAr ? 'اختر الأصناف من الشبكة — ستظهر هنا' : 'Selectionnez des articles'}</p>
            ) : renderCartBody('max-h-[46vh]')}
          </div>
        </div>
        </div>

        {/* cart bar — موبايل فقط */}
        {cart.length > 0 && (
          <div className="lg:hidden fixed bottom-16 inset-x-2 z-20 bg-card border rounded-2xl shadow-xl p-3 space-y-2 max-w-3xl mx-auto" data-testid="resto-cart">
            {renderCartBody('max-h-32')}
          </div>
        )}

        {/* p561: حوار الصنف الموحّد — حجم + إضافات + سعر مخصص */}
        {modFor && selVar && (
          <div className="fixed inset-0 z-30 bg-black/50 flex items-end md:items-center md:justify-center" onClick={() => { setModFor(null); setEditKey(null); setDlgFocus(null); }}>
            <div className="bg-background w-full md:max-w-lg rounded-t-2xl md:rounded-2xl p-4 space-y-4 max-h-[80vh] overflow-y-auto" onClick={e => e.stopPropagation()} data-testid="resto-mod-dialog">
              <div className="flex items-center gap-3">
                {modFor.image_url && <img src={modFor.image_url} alt="" className="h-14 w-14 rounded-xl object-cover border" />}
                <h3 className="font-bold text-lg flex-1">{modFor.base}</h3>
              </div>

              {modFor.variants.length > 1 && (
                <div data-testid="pos-size-section">
                  <div className="flex items-center justify-between mb-1.5 gap-2 flex-wrap">
                    <p className="font-semibold text-sm">{isAr ? 'الحجم' : 'Taille'} *</p>
                    <Button type="button" variant={sizePriceMode ? 'secondary' : 'outline'} size="sm" className="h-8 text-xs"
                      onClick={() => {
                        if (!sizePriceMode) {
                          const init = {};
                          for (const v of modFor.variants) init[v.id] = String(v.retail_price ?? 0);
                          setSizePriceDrafts(init);
                        }
                        setSizePriceMode(m => !m);
                      }}
                      data-testid="pos-size-price-mode-btn">
                      {sizePriceMode ? (isAr ? 'رجوع لاختيار الحجم' : 'Retour au choix') : (isAr ? 'تعديل أسعار الأحجام' : 'Modifier les prix')}
                    </Button>
                  </div>
                  {!sizePriceMode ? (
                    <div className="flex flex-wrap gap-2">
                      {modFor.variants.map(v => {
                        const lblM = (dn(v)).match(SIZE_RE);  /* p602 */ const lbl = (lblM && (lblM[1] || lblM[2] || lblM[3])) || dn(v);  // p602
                        const sel = selVar.id === v.id;
                        return (
                          <Button key={v.id} type="button" variant={sel ? 'default' : 'outline'}
                            data-testid={`resto-size-${lbl}`}
                            onClick={() => { setSelVar(v); if (!editKey) setCustPrice(''); }}>
                            <span dir="ltr">{lbl}</span> — {fmt(v.retail_price)}
                          </Button>
                        );
                      })}
                    </div>
                  ) : (
                    <div className="space-y-2 rounded-xl border bg-muted/30 p-2.5" data-testid="pos-size-price-editor">
                      <p className="text-xs text-muted-foreground">{isAr ? 'غيّر سعر كل حجم ثم اضغط «حفظ» — يُحفظ نهائياً في بطاقة المنتج ويُطبَّق على كل الأحجام والكاشير.' : 'Modifiez puis enregistrez — applique a tous les postes.'}</p>
                      {modFor.variants.map(v => {
                        const lblM = (dn(v)).match(SIZE_RE);
                        const lbl = (lblM && (lblM[1] || lblM[2] || lblM[3])) || dn(v);
                        return (
                          <div key={v.id} className="flex items-center gap-2">
                            <span className="flex-1 text-sm font-bold">{lbl}</span>
                            <Input value={sizePriceDrafts[v.id] ?? ''}
                              onChange={e => setSizePriceDrafts(prev => ({ ...prev, [v.id]: e.target.value.replace(/[^0-9.]/g, '') }))}
                              inputMode="decimal" dir="ltr" className="w-28 text-center font-bold bg-white"
                              data-testid={`pos-size-price-input-${lbl}`} />
                            <Button type="button" size="sm" variant="outline" disabled={sizePriceSaving}
                              onClick={() => saveSizePrices(v.id)} data-testid={`pos-size-price-save-${lbl}`}>
                              {isAr ? 'حفظ' : 'OK'}
                            </Button>
                          </div>
                        );
                      })}
                      <Button type="button" size="sm" className="w-full" disabled={sizePriceSaving}
                        onClick={() => saveSizePrices(null)} data-testid="pos-size-prices-save-all">
                        {sizePriceSaving ? (isAr ? 'جارٍ الحفظ...' : 'Enregistrement...') : (isAr ? 'حفظ جميع الأسعار المعدّلة' : 'Enregistrer tout')}
                      </Button>
                    </div>
                  )}
                </div>
              )}

              {(selVar.modifier_groups || []).map(g => (
                <div key={g.name} className={dlgFocus === 'mods' ? 'ring-2 ring-primary rounded-lg p-1.5' : ''}>  {/* p624 */}
                  <p className="font-semibold text-sm mb-1">{(isAr ? (GRP_AR[g.name] || g.name) : g.name)}{g.required ? ' *' : ''}</p>
                  <div className="flex flex-wrap gap-2">
                    {(g.options || []).map(op => {
                      const sel = (modSel[g.name] || []).includes(op.name);
                      return (
                        <Button key={op.name} variant={sel ? 'default' : 'outline'}
                          data-testid={`resto-mod-${op.name}`}
                          onClick={() => setModSel(prev => {
                            const cur = prev[g.name] || [];
                            const next = cur.includes(op.name) ? cur.filter(x => x !== op.name)
                              : (g.max_select === 1 ? [op.name] : [...cur, op.name]);
                            return { ...prev, [g.name]: next };
                          })}>
                          {(op.product_id && prodById.get(op.product_id)) ? dn(prodById.get(op.product_id)) : op.name}{op.price_delta ? ` (+${fmt(op.price_delta)})` : ''}
                        </Button>
                      );
                    })}
                  </div>
                </div>
              ))}

              {/* p621: «بدون» — حذف مكوّنات بطلب الزبون (بدون جبن…) */}
              {(selVar.removable_ingredients || []).length > 0 && (
                <div className={dlgFocus === 'without' ? 'ring-2 ring-red-500 rounded-lg p-1.5' : ''}>  {/* p624 */}
                  <p className="font-semibold text-sm mb-1 text-red-600">{isAr ? 'بدون (حذف مكوّنات)' : 'Sans (retirer)'}</p>
                  <div className="flex flex-wrap gap-2" data-testid="resto-without-group">
                    {(selVar.removable_ingredients || []).map(ri => {
                      const sel = remSel.includes(ri.product_id);
                      const lbl = (ri.product_id && prodById.get(ri.product_id)) ? dn(prodById.get(ri.product_id)) : ((isAr ? (ri.name_ar || ri.name) : (ri.name_en || ri.name)) || ri.name);
                      return (
                        <Button key={ri.product_id} variant={sel ? 'destructive' : 'outline'}
                          data-testid={`resto-without-${ri.product_id}`}
                          onClick={() => setRemSel(prev => prev.includes(ri.product_id) ? prev.filter(x => x !== ri.product_id) : [...prev, ri.product_id])}>
                          {isAr ? 'بدون ' : 'Sans '}{lbl}
                        </Button>
                      );
                    })}
                  </div>
                </div>
              )}

              <div>
                <p className="font-semibold text-sm mb-1">{isAr ? 'سعر مخصص (اختياري — يتجاوز سعر القائمة)' : 'Prix personnalise (optionnel)'}</p>
                <Input
                  value={custPrice}
                  onChange={e => setCustPrice(e.target.value.replace(/[^0-9.]/g, ''))}
                  inputMode="decimal"
                  dir="ltr"
                  className="text-center font-bold"
                  placeholder={String(selVar.retail_price ?? '')}
                  data-testid="resto-custom-price"
                />
              </div>

              <Button className="w-full" data-testid="resto-mod-confirm"
                onClick={() => {
                  const groups = selVar?.modifier_groups || [];
                  for (const g of groups) if (g.required && !(modSel[g.name] || []).length) { toast.error((isAr ? 'اختر من: ' : 'Choix: ') + g.name); return; }
                  const mods = [];
                  for (const g of groups) for (const opName of (modSel[g.name] || [])) {
                    const op = (g.options || []).find(o2 => o2.name === opName);
                    if (op) mods.push({ group: g.name, option: op.name, price_delta: Number(op.price_delta) || 0, product_id: op.product_id || null, qty: op.qty || 1 });
                  }
                  // p621: «بدون» — المكوّنات المحذوفة تُحفظ مع السطر وتُرسل للمطبخ والمخزون
                  const removed = (selVar?.removable_ingredients || [])
                    .filter(ri => remSel.includes(ri.product_id))
                    .map(ri => ({ product_id: ri.product_id, name: ri.name || ri.name_ar || ri.name_en }));
                  if (editKey) {
                    // p589: تحديث السطر الموجود بدل إضافة سطر جديد
                    const delta2 = mods.reduce((a, m) => a + (Number(m.price_delta) || 0), 0);
                    const baseP = custPrice.trim() && !isNaN(Number(custPrice)) ? Number(custPrice) : (Number(selVar.retail_price) || 0);
                    const _oldLine = cart.find(x => x.key === editKey); const _tk = !!(_oldLine && _oldLine.takeaway);
                    const newKey = selVar.id + '|' + mods.map(m => m.option).join('+') + '|' + baseP + '|' + removed.map(x => x.product_id).sort().join('+') + '|' + (_tk ? 'T' : 'N');
                    setCart(prev => {
                      const old = prev.find(x => x.key === editKey);
                      if (!old) return prev;
                      const others = prev.filter(x => x.key !== editKey);
                      const dup = others.find(x => x.key === newKey);
                      const updated = {
                        key: newKey, product_id: selVar.id,
                        name: dn(selVar),
                        price: baseP + delta2, qty: old.qty + (dup ? dup.qty : 0), mods, removed, takeaway: !!old.takeaway,  // p671
                      };
                      return [...others.filter(x => x.key !== newKey), updated];
                    });
                  } else {
                    addDish(selVar, mods, custPrice.trim() || null, removed);  // p621
                  }
                  setModFor(null); setSelVar(null); setModSel({}); setCustPrice(''); setEditKey(null); setRemSel([]); setDlgFocus(null);  // p621+p624
                }}>
                {editKey ? (isAr ? 'تحديث السطر' : 'Mettre a jour') : (isAr ? 'إضافة للطلب' : 'Ajouter')}
              </Button>
            </div>
          </div>
        )}

        {/* p624: حوار طلب التوصيل */}
      {/* p625: حوار إعدادات شاشة الزبون الخلفية */}
      <Dialog open={cdOpen} onOpenChange={setCdOpen}>
        <DialogContent dir="rtl" className="max-w-md" data-testid="cust-display-dialog">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2"><Monitor className="h-5 w-5" />{isAr ? 'شاشة الزبون الخلفية' : 'Ecran client arriere'}</DialogTitle>
          </DialogHeader>
          <div className="space-y-3">
            <p className="text-sm text-muted-foreground">{isAr ? 'شاشة ثانية موجهة للزبون تعرض المجموع الكلي لحظيًا أثناء إعداد الطلب.' : 'Un second ecran oriente client affiche le total en direct.'}</p>
            <label className="flex items-center justify-between border rounded-lg px-3 py-2">
              <span className="font-bold text-sm">{isAr ? 'تفعيل البث للشاشة' : 'Activer la diffusion'}</span>
              <input type="checkbox" checked={cdEnabled} data-testid="cd-enabled" className="h-5 w-5"
                onChange={(e) => { setCdEnabled(e.target.checked); try { localStorage.setItem('nt_cd_enabled', e.target.checked ? '1' : '0'); } catch (_e2) { /* تجاهل */ } }} />
            </label>
            <label className="flex items-center justify-between border rounded-lg px-3 py-2">
              <span className="font-bold text-sm">{isAr ? 'عرض تفاصيل الأصناف' : 'Afficher les articles'}</span>
              <input type="checkbox" checked={cdLines} data-testid="cd-lines" className="h-5 w-5"
                onChange={(e) => { setCdLines(e.target.checked); try { localStorage.setItem('nt_cd_lines', e.target.checked ? '1' : '0'); } catch (_e2) { /* تجاهل */ } }} />
            </label>
            {/* p626: الشاشة الصغيرة VFD المدمجة في جهاز الكاشير */}
            <label className="flex items-center justify-between border rounded-lg px-3 py-2">
              <span className="font-bold text-sm">{isAr ? 'شاشة العرض الصغيرة VFD (المدمجة في الجهاز)' : 'Afficheur VFD integre'}</span>
              <input type="checkbox" checked={vfdEnabled} data-testid="vfd-enabled" className="h-5 w-5"
                onChange={(e) => { setVfdEnabled(e.target.checked); try { localStorage.setItem('nt_vfd_enabled', e.target.checked ? '1' : '0'); } catch (_e2) { /* تجاهل */ } }} />
            </label>
            <p className="text-[11px] text-muted-foreground leading-relaxed -mt-1">{isAr ? 'تعرض المجموع على شاشة الزبون الزرقاء الصغيرة — تتطلب تشغيل وكيل الطابعة على جهاز الكاشير.' : 'Affiche le total sur le petit ecran bleu — necessite l agent d impression.'}</p>
            <Button className="w-full min-h-[48px] text-base" onClick={openCustDisplay} data-testid="cd-open-window">
              <Monitor className="h-5 w-5 ml-2" />{isAr ? 'فتح شاشة الزبون' : "Ouvrir l'ecran client"}
            </Button>
            <p className="text-[11px] text-muted-foreground text-center leading-relaxed">{isAr ? 'افتح النافذة ثم اسحبها إلى الشاشة المقابلة للزبون واضغط F11 لملء الشاشة — تعمل على نفس الجهاز والمتصفح.' : 'Glissez la fenetre sur l ecran client puis F11 — meme appareil et navigateur.'}</p>
          </div>
        </DialogContent>
      </Dialog>

      {/* p642: تحديد العائلات المسموح ظهورها في POS المطعم */}
      <Dialog open={visDlgOpen} onOpenChange={setVisDlgOpen}>
        <DialogContent dir="rtl" className="max-w-md" data-testid="fam-vis-dialog">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2"><SlidersHorizontal className="h-5 w-5" />{isAr ? 'العائلات الظاهرة في POS' : 'Familles visibles dans le POS'}</DialogTitle>
          </DialogHeader>
          <div className="space-y-2">
            <p className="text-sm text-muted-foreground">{isAr ? 'حدّد عائلات المنتجات التي تظهر في واجهة POS المطعم — العائلة غير المحددة تُخفى مع منتجاتها. تحديد الكل = إظهار كل العائلات.' : 'Cochez les familles autorisees — une famille decochee est masquee avec ses produits.'}</p>
            <div className="flex gap-2">
              <Button variant="outline" size="sm" onClick={() => setVisSel(Object.fromEntries(families.map(f => [f, true])))} data-testid="fam-vis-all">{isAr ? 'تحديد الكل' : 'Tout cocher'}</Button>
              <Button variant="outline" size="sm" onClick={() => setVisSel(Object.fromEntries(families.map(f => [f, false])))} data-testid="fam-vis-none">{isAr ? 'إلغاء تحديد الكل' : 'Tout decocher'}</Button>
            </div>
            <div className="max-h-[50vh] overflow-y-auto space-y-1.5">
              {families.map(f => (
                <label key={f} className="flex items-center justify-between border rounded-lg px-3 py-2 cursor-pointer" data-testid={`fam-vis-row-${f}`}>
                  <span className="flex items-center gap-2 font-bold text-sm">
                    {familyImgs[f]
                      ? <img src={familyImgs[f]} alt="" className="h-7 w-7 rounded-full object-cover border" loading="lazy" />
                      : <span className="h-3.5 w-3.5 rounded-full inline-block shrink-0" style={{ background: famColor(f) }} />}
                    {(isAr && familyAr[f]) ? familyAr[f] : f}
                  </span>
                  <input type="checkbox" className="h-5 w-5" checked={!!visSel[f]}
                    onChange={(e) => setVisSel(prev => ({ ...prev, [f]: e.target.checked }))} />
                </label>
              ))}
            </div>
            {!families.some(f => visSel[f]) && (
              <p className="text-[11px] text-red-600 font-bold">{isAr ? 'تنبيه: إلغاء تحديد كل العائلات يخفي كل المنتجات من الشاشة' : 'Attention: tout decocher masque tous les produits'}</p>
            )}
            <Button className="w-full min-h-[48px] text-base" onClick={saveVisibleFamilies} data-testid="fam-vis-save">
              {isAr ? 'حفظ' : 'Enregistrer'}
            </Button>
          </div>
        </DialogContent>
      </Dialog>

      {/* p651/F7: وجبة موظف — استهلاك بتكلفة بلا بيع */}
      <Dialog open={smOpen} onOpenChange={setSmOpen}>
        <DialogContent className="max-w-sm" dir="rtl" data-testid="staff-meal-dialog">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2"><UtensilsCrossed className="h-5 w-5" />{isAr ? 'وجبة موظف' : 'Repas employe'}</DialogTitle>
          </DialogHeader>
          <div className="space-y-3">
            <p className="text-[11px] text-muted-foreground">{isAr ? 'اختر الموظف من قائمة العمال؛ تُخصم مكوّنات الوجبة من المخزون وتُخصم قيمتها من رصيد راتبه مباشرة.' : 'Choisissez un employé ; la valeur du repas est déduite de son solde salarial.'}</p>
            <Select value={smWorkerId} onValueChange={setSmWorkerId}>
              <SelectTrigger className="w-full min-h-[44px]" data-testid="sm-worker"><SelectValue placeholder={isAr ? 'اسم الموظف * — اختر من قائمة العمال…' : 'Employé * — liste des ouvriers…'} /></SelectTrigger>
              <SelectContent className="max-h-64">
                {smWorkers.map(w => (
                  <SelectItem key={w.id} value={w.id} data-testid={`sm-worker-${w.id}`}>
                    {w.name}{w.role ? ` — ${w.role}` : ''}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {!smWorkers.length && <p className="text-xs text-amber-700">{isAr ? 'جارٍ تحميل قائمة العمال أو لا يوجد عمال نشطون.' : 'Chargement de la liste des employés…'}</p>}
            <Select value={smProduct} onValueChange={setSmProduct}>
              <SelectTrigger className="w-full min-h-[44px]" data-testid="sm-product"><SelectValue placeholder={isAr ? 'اختر الصنف…' : 'Choisir…'} /></SelectTrigger>
              <SelectContent className="max-h-64">
                {products.map(p => (
                  <SelectItem key={p.id} value={p.id} data-testid={`sm-item-${p.id}`}>{dn(p)}</SelectItem>
                ))}
              </SelectContent>
            </Select>
            <div className="flex items-center gap-2">
              <span className="text-sm font-bold shrink-0">{isAr ? 'الكمية' : 'Qte'}</span>
              <Input value={smQty} onChange={e => setSmQty(e.target.value.replace(/[^0-9.,]/g, ''))}
                inputMode="decimal" dir="ltr" className="text-center" data-testid="sm-qty" />
            </div>
            {smProduct && smWorkerId && (() => {
              const prod = products.find(p => p.id === smProduct);
              const q = Number(String(smQty).replace(',', '.')) || 0;
              const amount = (Number(prod?.retail_price) || 0) * q;
              return <div className="rounded-lg bg-amber-50 border border-amber-300 p-2.5 text-sm font-bold text-amber-800" data-testid="sm-deduction-preview">
                {isAr ? 'المبلغ الذي سيُخصم من الراتب: ' : 'Déduction du salaire : '}<b dir="ltr">{fmt(amount)} {isAr ? 'دج' : 'DA'}</b>
              </div>;
            })()}
            <Input value={smNote} onChange={e => setSmNote(e.target.value)}
              placeholder={isAr ? 'ملاحظة (اختياري)' : 'Note (optionnel)'} data-testid="sm-note" />
            <Button className="w-full min-h-[48px]" disabled={smBusy || !smWorkerId || !smProduct} onClick={sendStaffMeal} data-testid="sm-confirm">
              <UtensilsCrossed className="h-5 w-5 ml-1" />{isAr ? 'تأكيد — خصم من المخزون والراتب' : 'Confirmer et déduire'}
            </Button>
          </div>
        </DialogContent>
      </Dialog>

        <Dialog open={delivOpen} onOpenChange={setDelivOpen}>
          <DialogContent className="max-w-sm" dir="rtl" data-testid="resto-delivery-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2"><Truck className="h-5 w-5" />{isAr ? 'طلب توصيل جديد' : 'Nouvelle livraison'}</DialogTitle>
            </DialogHeader>
            <div className="space-y-3">
              <div className="rounded-lg bg-orange-50 border border-orange-200 text-center py-1.5 font-extrabold text-orange-700" dir="ltr">
                {fmt(total)} {isAr ? 'دج' : 'DA'} · {count} {isAr ? 'صنف' : 'articles'}
              </div>
              <Input value={delivName} onChange={e => setDelivName(e.target.value)}
                placeholder={isAr ? 'اسم الزبون *' : 'Nom du client *'} data-testid="resto-delivery-name" />
              <Input value={delivPhone} onChange={e => setDelivPhone(e.target.value)}
                placeholder={isAr ? 'هاتف الزبون' : 'Telephone'} inputMode="tel" dir="ltr" className="text-center" data-testid="resto-delivery-phone" />
              <Input value={delivAddress} onChange={e => setDelivAddress(e.target.value)}
                placeholder={isAr ? 'العنوان (الحي، الشارع…)' : 'Adresse'} data-testid="resto-delivery-address" />
              <Input value={delivFee} onChange={e => setDelivFee(e.target.value.replace(/[^0-9.]/g, ''))}
                placeholder={isAr ? 'رسوم التوصيل (دج)' : 'Frais de livraison'} inputMode="decimal" dir="ltr" className="text-center" data-testid="resto-delivery-fee" />
              <Button className="w-full min-h-[48px] bg-orange-600 hover:bg-orange-700 text-white" disabled={sending}
                onClick={sendDelivery} data-testid="resto-delivery-confirm">
                <Truck className="h-5 w-5 ml-1" />{isAr ? 'تأكيد وإرسال للمطبخ' : 'Confirmer'}
              </Button>
            </div>
          </DialogContent>
        </Dialog>

        {/* table bill dialog: pay + discount + checkout */}
        <Dialog open={!!billOrder} onOpenChange={(o) => !o && setBill(null)}>
          <DialogContent className="max-w-sm" dir="rtl" data-testid="resto-bill-dialog">
            <DialogHeader><DialogTitle>{isAr ? 'الفاتورة' : 'Facture'} — {billOrder?.code}</DialogTitle></DialogHeader>
            {billOrder && (
              <div className="space-y-3">
                <ul className="text-sm space-y-1 border rounded p-2 max-h-44 overflow-y-auto">
                  {(billOrder.items || []).map((it, i) => (
                    <li key={i} className="flex justify-between gap-2">
                      <span>{it.product_name}{it.note ? <span className="text-xs text-amber-700"> ({it.note})</span> : null}</span>
                      <span className="font-mono">×{it.quantity}</span>
                    </li>
                  ))}
                </ul>
                <div className="flex items-center justify-between text-sm border rounded p-2" data-testid="resto-bill-total">
                  <span className="font-bold">{isAr ? 'الإجمالي' : 'Total'}: {billOrder.discount_amount > 0 ? (
                    <>
                      <span className="font-mono line-through text-muted-foreground text-xs" dir="ltr">{billOrder.total}</span>{' '}
                      <span className="font-mono text-emerald-700" dir="ltr">{fmt(billOrder.final_total)} {isAr ? 'دج' : 'DA'}</span>
                    </>
                  ) : (
                    <span className="font-mono" dir="ltr">{fmt(billOrder.total)} {isAr ? 'دج' : 'DA'}</span>
                  )}</span>
                  {billOrder.payment_status === 'paid'
                    ? <Badge className="bg-emerald-600">{isAr ? 'مدفوع' : 'Paye'}</Badge>
                    : <Badge variant="destructive">{isAr ? 'غير مدفوع' : 'Non paye'}</Badge>}
                </div>
                {(billOrder.payment_status === 'paid' || billOrder.payment_status === 'partial' || (billOrder.payments || []).length > 0) ? (
                  <p className="text-xs font-bold text-amber-700 bg-amber-50 border rounded-lg p-2" data-testid="resto-disc-blocked-note">
                    {isAr ? 'الطلب مدفوع — لا يمكن خصم مباشر يغيّر الطلب دون الفاتورة. استدعِه من «طلبات المطبخ» لتعديله بعكس الفاتورة.' : 'Commande déjà payée.'}
                  </p>
                ) : (
                <div className="flex items-center gap-1">
                  <Select value={discType} onValueChange={setDiscType}>
                    <SelectTrigger className="w-20 h-9" data-testid="resto-disc-type"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="percent">%</SelectItem>
                      <SelectItem value="amount">{isAr ? 'دج' : 'DA'}</SelectItem>
                    </SelectContent>
                  </Select>
                  <Input value={discValue} onChange={e => setDiscValue(e.target.value)} type="number" min="0"
                    className="w-24 h-9" dir="ltr" placeholder="0" data-testid="resto-disc-value" />
                  <Button size="sm" variant="outline" className="h-9" onClick={() => applyDiscount(billOrder.id)} data-testid="resto-disc-apply">
                    <Percent className="h-4 w-4 ml-1" />{isAr ? 'خصم' : 'Remise'}
                  </Button>
                </div>
                )}
                {billOrder.payment_status !== 'paid' && (
                  <Button className="w-full min-h-[48px]" onClick={() => payOrder(billOrder.id)} data-testid="resto-bill-pay">
                    <Banknote className="h-4 w-4 ml-1" />{isAr ? 'تأكيد الدفع (كاش)' : 'Paiement cash'}
                  </Button>
                )}
                <Button variant="outline" className="w-full min-h-[44px]" data-testid="resto-bill-checkout"
                  disabled={billOrder.payment_status !== 'paid'}
                  onClick={() => checkoutTable(tables.find(t => t.active_order_id === billOrder.id) || { id: billOrder.table_id })}>
                  {billOrder.payment_status === 'paid' ? (isAr ? 'إنهاء وتحرير الطاولة' : 'Cloturer la table') : (isAr ? 'تحرير الطاولة بعد تحصيل الفاتورة كاملة' : 'Payer avant libération')}
                </Button>
              </div>
            )}
          </DialogContent>
        </Dialog>

        {/* p643: حوار الدفع النقدي — المبلغ المستلم والباقي المُرجَع للزبون يُحسب مباشرة ويُسجَّل */}
        <Dialog open={!!payDlg} onOpenChange={(o) => !o && setPayDlg(null)}>
          <DialogContent className="max-w-sm" dir="rtl" data-testid="resto-pay-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2"><Banknote className="h-5 w-5" />{isAr ? 'الدفع النقدي' : 'Paiement cash'}</DialogTitle>
            </DialogHeader>
            {payDlg && (() => {
              const recv = Number(String(cashRecv).replace(',', '.')) || 0;
              const change = Math.round((recv - payDlg.total) * 100) / 100;
              return (
                <div className="space-y-3">
                  <div className="grid grid-cols-2 gap-2">
                    <Button variant={payMethod === 'cash' ? 'default' : 'outline'} className="min-h-[44px]" onClick={() => setPayMethod('cash')} data-testid="pay-method-cash">
                      <Banknote className="h-4 w-4 ml-1" />{isAr ? 'نقدًا (كاش)' : 'Espèces'}
                    </Button>
                    <Button variant={payMethod === 'card' ? 'default' : 'outline'} className="min-h-[44px]" onClick={() => { setPayMethod('card'); setCashRecv(String(payDlg.total)); }} data-testid="pay-method-card">
                      {isAr ? 'بطاقة بنكية' : 'Carte bancaire'}
                    </Button>
                  </div>
                  <div className="text-center border rounded-xl p-3 bg-muted/40">
                    <div className="text-xs text-muted-foreground">{payDlg.fullTotal != null && payDlg.fullTotal > payDlg.total + 0.01 ? (isAr ? 'المتبقي للدفع' : 'Reste à payer') : (isAr ? 'إجمالي الطلب' : 'Total')}</div>
                    <div className="text-2xl font-extrabold" dir="ltr" data-testid="pay-due-total">{fmt(payDlg.total)} {isAr ? 'دج' : 'DA'}</div>
                    {payDlg.fullTotal != null && payDlg.fullTotal > payDlg.total + 0.01 && (
                      <div className="text-xs text-muted-foreground mt-1" data-testid="pay-paid-before">{isAr ? `المجموع الكلي ${fmt(payDlg.fullTotal)} — دُفع سابقًا ${fmt(payDlg.fullTotal - payDlg.total)}` : `Total ${fmt(payDlg.fullTotal)}`}</div>
                    )}
                  </div>
                  {payMethod === 'cash' ? (<>
                  <div className="grid grid-cols-3 gap-1.5">
                    <Button variant="outline" size="sm" className="col-span-3 min-h-[40px] font-extrabold"
                      onClick={() => setCashRecv(String(payDlg.total))} data-testid="pay-exact">
                      {isAr ? `المبلغ بالضبط — ${fmt(payDlg.total)} دج` : `Montant exact — ${fmt(payDlg.total)}`}
                    </Button>
                    {[500, 1000, 2000, 5000].map(v => (
                      <Button key={v} variant={recv === v ? 'default' : 'outline'} size="sm" className="min-h-[44px] font-bold" dir="ltr"
                        onClick={() => setCashRecv(String(v))} data-testid={`pay-quick-${v}`}>{fmt(v)}</Button>
                    ))}
                  </div>
                  <div>
                    <label className="text-xs font-bold text-muted-foreground">{isAr ? 'المبلغ المستلم من الزبون' : 'Montant recu du client'}</label>
                    <Input value={cashRecv} onChange={e => setCashRecv(e.target.value)} inputMode="decimal" dir="ltr"
                      className="text-center text-xl font-extrabold h-12" data-testid="pay-received" />
                  </div>
                  <div className={`text-center border rounded-xl p-3 ${change >= 0 ? 'bg-emerald-50 border-emerald-300' : 'bg-red-50 border-red-300'}`} data-testid="pay-change">
                    <div className="text-xs font-bold">{isAr ? 'الباقي المُرجَع للزبون' : 'Monnaie a rendre'}</div>
                    <div className={`text-2xl font-extrabold ${change >= 0 ? 'text-emerald-700' : 'text-red-700'}`} dir="ltr">
                      {change >= 0 ? `${fmt(change)} ${isAr ? 'دج' : 'DA'}` : (isAr ? 'المبلغ ناقص' : 'Insuffisant')}
                    </div>
                  </div>
                  </>) : (
                    <div className="text-center text-sm font-bold text-emerald-700 bg-emerald-50 border rounded-xl p-3" data-testid="pay-card-info">
                      {isAr ? 'سيُسجّل الدفع بطريقة «بنك/بطاقة» في الفاتورة.' : 'Paiement par carte.'}
                    </div>
                  )}
                  <Button className="w-full min-h-[52px] text-base" disabled={sending || payBusy || (payMethod === 'cash' && recv + 1e-9 < payDlg.total)}
                    onClick={confirmPay} data-testid="pay-confirm">
                    <Banknote className="h-5 w-5 ml-1" />{isAr ? 'تأكيد الدفع' : 'Confirmer le paiement'}
                  </Button>
                </div>
              );
            })()}
          </DialogContent>
        </Dialog>

        {/* p633: حوار طلبات اليوم — عرض + استدعاء للتعديل + تحويل النوع */}
        <Dialog open={todayOpen} onOpenChange={(v) => { setTodayOpen(v); if (!v) setTypeFor(null); }}>
          <DialogContent dir="rtl" className="max-w-2xl max-h-[90vh] overflow-y-auto" data-testid="today-orders-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <ClipboardList className="h-5 w-5" />{isAr ? 'طلبات المطبخ حسب الفترة' : 'Commandes cuisine par période'}
                <Button variant="ghost" size="sm" className="mr-auto" onClick={fetchTodayOrders} disabled={todayBusy} data-testid="today-orders-refresh">
                  <RefreshCw className={`h-4 w-4 ${todayBusy ? 'animate-spin' : ''}`} />
                </Button>
              </DialogTitle>
            </DialogHeader>
            <div className="space-y-2">
              <div className="grid grid-cols-3 sm:grid-cols-5 gap-1.5" data-testid="orders-range-presets">
                {[['today', isAr ? 'اليوم' : "Aujourd'hui"], ['yesterday', isAr ? 'الأمس' : 'Hier'], ['week', isAr ? 'الأسبوع' : 'Semaine'], ['month', isAr ? 'هذا الشهر' : 'Ce mois'], ['custom', isAr ? 'تخصيص التاريخ' : 'Dates']].map(([k, lbl]) => (
                  <Button key={k} size="sm" variant={orderRange === k ? 'default' : 'outline'} className="min-h-[40px] text-xs font-bold"
                    data-testid={`orders-range-${k}`}
                    onClick={() => { setOrderRange(k); if (k !== 'custom') fetchTodayOrders(k, orderFrom, orderTo); }}>
                    {lbl}
                  </Button>
                ))}
              </div>
              {orderRange === 'custom' && (
                <div className="flex items-end gap-2 flex-wrap rounded-lg border p-2" data-testid="orders-custom-row">
                  <label className="text-xs font-bold">{isAr ? 'من' : 'Du'}<Input type="date" value={orderFrom} onChange={e => setOrderFrom(e.target.value)} className="h-9 w-40 mt-1" dir="ltr" data-testid="orders-from" /></label>
                  <label className="text-xs font-bold">{isAr ? 'إلى' : 'Au'}<Input type="date" value={orderTo} onChange={e => setOrderTo(e.target.value)} className="h-9 w-40 mt-1" dir="ltr" data-testid="orders-to" /></label>
                  <Button size="sm" className="h-9" disabled={todayBusy || !orderFrom || !orderTo} onClick={() => fetchTodayOrders('custom', orderFrom, orderTo)} data-testid="orders-custom-apply">{isAr ? 'عرض' : 'Voir'}</Button>
                </div>
              )}
              {unpaidClosed.length > 0 && (
                <div className="rounded-xl border-2 border-amber-400 bg-amber-50/60 p-2.5 space-y-2" data-testid="unpaid-closed-box">
                  <div className="text-xs font-black text-amber-800">{isAr ? `طلبات سابقة أُغلقت بدون تحصيل — اضغط «تحصيل كاش» لتسجيل فاتورتها فعليًا (${unpaidClosed.length})` : `Commandes non encaissées (${unpaidClosed.length})`}</div>
                  <div className="max-h-48 overflow-y-auto space-y-1.5">
                    {unpaidClosed.map(o => (
                      <div key={o.id} className="flex items-center gap-2 bg-background rounded-lg border p-2 text-xs flex-wrap" data-testid={`unpaid-closed-${o.id}`}>
                        <span className="font-bold" dir="ltr">{o.code}</span>
                        <span className="text-muted-foreground" dir="ltr">{new Date(o.created_at).toLocaleDateString('fr-FR', { timeZone: 'Africa/Algiers' })}</span>
                        <span className="font-black text-primary mr-auto">{fmt(o.final_total ?? o.total)} دج</span>
                        <Button size="sm" className="h-8 bg-emerald-600 hover:bg-emerald-700" onClick={() => payOrder(o.id)} data-testid={`unpaid-closed-pay-${o.id}`}>{isAr ? 'تحصيل كاش' : 'Encaisser'}</Button>
                      </div>
                    ))}
                  </div>
                </div>
              )}
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <div className="text-xs text-muted-foreground font-bold">{isAr ? `عدد الطلبات: ${todayOrders.length}` : `${todayOrders.length} commandes`}</div>
                <Button size="sm" variant="outline" className="text-xs h-8" disabled={todayBusy} onClick={markOldPaidServed} data-testid="pos-mark-old-served-btn">
                  {isAr ? 'تمييز المدفوع القديم (+ساعتين) كمُسلَّم' : 'Marquer anciennes payées servies'}
                </Button>
              </div>
              {todayOrders.length === 0 && !todayBusy && (
                <p className="text-center text-muted-foreground py-6" data-testid="today-orders-empty">{isAr ? 'لا طلبات في الفترة المحددة' : 'Aucune commande sur la période'}</p>
              )}
              {todayOrders.map(o => {
                const ti = orderTypeInfo(o);
                const si = orderStatusInfo(o.status);
                const editable = isEditableOrder(o);
                return (
                  <div key={o.id} className="rounded-xl border p-2.5 space-y-2" data-testid={`today-order-${o.id}`}>
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-extrabold text-sm" dir="ltr">{o.code}</span>
                      <Badge className={ti.cls} data-testid={`today-order-type-${o.id}`}>{ti.label}</Badge>
                      <Badge className={si.cls}>{si.label}</Badge>
                      {o.payment_status === 'paid' && <Badge className="bg-emerald-700">{isAr ? 'مدفوع' : 'Paye'}</Badge>}
                      <span className="text-xs text-muted-foreground" dir="ltr">{hhmm(o.created_at)}</span>
                      <span className="mr-auto font-black text-primary" dir="ltr">{fmt(o.final_total ?? o.total)} {isAr ? 'دج' : 'DA'}</span>
                    </div>
                    <div className="text-xs text-muted-foreground truncate">
                      {(o.items || []).map(it => `${it.product_name} ×${it.quantity}`).join(' · ')}
                    </div>
                    {o.needs_approval && o.status !== 'cancelled' && (
                      <div className="rounded-lg border border-violet-200 bg-violet-50/60 p-2 space-y-1.5" data-testid={`approval-box-${o.id}`}>
                        <div className="flex items-center justify-center">
                          <Badge className="bg-violet-600 text-white text-[11px]" data-testid={`today-pending-badge-${o.id}`}>
                            {o.source === 'kiosk' ? (isAr ? 'طلب كشك — بانتظار موافقتك' : 'Kiosque — en attente') : (isAr ? 'بانتظار موافقة الكاشير' : 'En attente de validation')}
                          </Badge>
                        </div>
                        <Button size="sm" className="w-full min-h-[44px] bg-violet-600 hover:bg-violet-700 text-white font-extrabold"
                          data-testid={`today-approve-${o.id}`} onClick={() => approveQr(o)}>
                          <Printer className="h-4 w-4 ml-1" />{isAr ? 'موافقة وإرسال للمطبخ' : 'Approuver + cuisine'}
                        </Button>
                      </div>
                    )}
                    {editable ? (
                      <>
                        <div className="flex gap-2">
                          <Button size="sm" variant="default" className="flex-1 min-h-[40px]" onClick={() => recallOrder(o)} data-testid={`today-recall-${o.id}`}>
                            <Pencil className="h-3.5 w-3.5 ml-1" />{isAr ? 'استدعاء للتعديل' : 'Rappeler'}
                          </Button>
                          <Button size="sm" variant="outline" className="flex-1 min-h-[40px]" data-testid={`today-type-${o.id}`}
                            onClick={() => { setTypeFor(typeFor?.id === o.id ? null : o); setTypeTable(''); setTypeName(''); setTypePhone(''); setTypeFee(''); }}>
                            <ArrowLeftRight className="h-3.5 w-3.5 ml-1" />{isAr ? 'تحويل النوع' : 'Convertir'}
                          </Button>
                        </div>
                        {o.payment_status === 'paid' && (
                          <p className="text-[11px] font-bold text-amber-700 text-center" data-testid={`today-paid-hint-${o.id}`}>
                            {isAr ? 'مدفوع — التعديل يعكس الفاتورة ويصححها والمخزون تلقائيًا' : 'Paye — la facture est corrigee automatiquement'}
                          </p>
                        )}
                      </>
                    ) : (
                      <p className="text-[11px] text-muted-foreground text-center">
                        {o.status === 'cancelled' ? (isAr ? 'ملغى' : 'Annulée')
                          : (isAr ? 'لا يقبل التعديل (منتهٍ أو مدفوع بدفعات متعددة)' : 'Non modifiable')}
                      </p>
                    )}
                    {o.status !== 'cancelled' && (
                      <Button size="sm" variant="outline" disabled={todayBusy}
                        className="w-full min-h-[40px] border-red-300 text-red-700 hover:bg-red-50 font-bold"
                        data-testid={`today-cancel-${o.id}`} onClick={() => cancelOrder(o)}>
                        <Ban className="h-3.5 w-3.5 ml-1" />{isAr ? 'إلغاء الطلب' : 'Annuler la commande'}
                      </Button>
                    )}
                    {typeFor?.id === o.id && editable && (
                      <div className="rounded-lg border-2 border-primary/40 bg-primary/5 p-2.5 space-y-2" data-testid={`today-type-editor-${o.id}`}>
                        <div className="grid grid-cols-3 gap-1.5">
                          <Button size="sm" variant={ti.kind === 'fast' ? 'default' : 'outline'} disabled={ti.kind === 'fast' || todayBusy}
                            onClick={() => changeType('fast')} data-testid={`today-convert-fast-${o.id}`}>
                            <Zap className="h-3.5 w-3.5 ml-1" />{isAr ? 'سريع' : 'Rapide'}
                          </Button>
                          <Button size="sm" variant={ti.kind === 'tables' ? 'default' : 'outline'} disabled={ti.kind === 'tables' || todayBusy || !typeTable}
                            onClick={() => changeType('tables')} data-testid={`today-convert-table-${o.id}`}>
                            <UtensilsCrossed className="h-3.5 w-3.5 ml-1" />{isAr ? 'طاولة' : 'Table'}
                          </Button>
                          <Button size="sm" variant={ti.kind === 'delivery' ? 'default' : 'outline'} disabled={ti.kind === 'delivery' || todayBusy || !typeName.trim()}
                            onClick={() => changeType('delivery')} data-testid={`today-convert-delivery-${o.id}`}>
                            <Truck className="h-3.5 w-3.5 ml-1" />{isAr ? 'توصيل' : 'Livraison'}
                          </Button>
                        </div>
                        {ti.kind !== 'tables' && (
                          <Select value={typeTable} onValueChange={setTypeTable}>
                            <SelectTrigger className="h-9" data-testid={`today-type-table-sel-${o.id}`}><SelectValue placeholder={isAr ? 'اختر طاولة فارغة…' : 'Table libre...'} /></SelectTrigger>
                            <SelectContent>
                              {tables.filter(t => !t.active_order_id).map(t => (
                                <SelectItem key={t.id} value={t.id}>{t.name}</SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        )}
                        {ti.kind !== 'delivery' && (
                          <div className="grid grid-cols-3 gap-1.5">
                            <Input value={typeName} onChange={e => setTypeName(e.target.value)} placeholder={isAr ? 'اسم الزبون *' : 'Nom *'} className="h-9" data-testid={`today-type-name-${o.id}`} />
                            <Input value={typePhone} onChange={e => setTypePhone(e.target.value)} placeholder={isAr ? 'هاتف' : 'Tel'} inputMode="tel" dir="ltr" className="h-9 text-center" data-testid={`today-type-phone-${o.id}`} />
                            <Input value={typeFee} onChange={e => setTypeFee(e.target.value.replace(/[^0-9.]/g, ''))} placeholder={isAr ? 'رسوم التوصيل' : 'Frais'} inputMode="decimal" dir="ltr" className="h-9 text-center" data-testid={`today-type-fee-${o.id}`} />
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </DialogContent>
        </Dialog>

        {/* p633: حوار حصة العمل — فتح وغلق في أي وقت */}
        <Dialog open={sessOpen} onOpenChange={setSessOpen}>
          <DialogContent dir="rtl" className="max-w-sm max-h-[90vh] overflow-y-auto" data-testid="session-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2"><Clock className="h-5 w-5" />{isAr ? 'حصة العمل' : 'Session de travail'}</DialogTitle>
            </DialogHeader>
            {sess ? (
              <div className="space-y-3">
                <div className="rounded-xl border-2 border-emerald-500/50 bg-emerald-50/60 dark:bg-emerald-950/30 p-3 text-center" data-testid="session-open-info">
                  <div className="text-[11px] font-bold text-muted-foreground">{isAr ? 'حصة مفتوحة منذ' : 'Ouverte depuis'}</div>
                  <div className="text-lg font-black text-emerald-700" dir="ltr">{hhmm(sess.opened_at)} · {new Date(sess.opened_at).toLocaleDateString('fr-DZ')}</div>
                  <div className="text-xs text-muted-foreground mt-1">{isAr ? 'رصيد الافتتاح' : 'Fond d ouverture'}: <b dir="ltr">{fmt(sess.opening_cash)} {isAr ? 'دج' : 'DA'}</b></div>
                </div>
                {/* p637: إحصائيات الحصة المفتوحة — مبيعات + عائلات + تكاليف + أجور + فائدة */}
                {sessStats && (
                  <div className="rounded-xl border p-2.5 space-y-2" data-testid="session-stats">
                    <div className="grid grid-cols-3 gap-1.5 text-center">
                      <div className="rounded-lg bg-muted/60 p-1.5">
                        <div className="text-[10px] text-muted-foreground font-bold">{isAr ? 'مبيعات الحصة' : 'Ventes'}</div>
                        <div className="font-black text-sm" dir="ltr">{fmt(sessStats.total_sales)}</div>
                        <div className="text-[10px] text-muted-foreground" dir="ltr">×{sessStats.sales_count}</div>
                      </div>
                      <div className="rounded-lg bg-muted/60 p-1.5">
                        <div className="text-[10px] text-muted-foreground font-bold">{isAr ? 'محصّل كاش' : 'Cash'}</div>
                        <div className="font-black text-sm text-emerald-700" dir="ltr">{fmt(sessStats.cash_sales)}</div>
                      </div>
                      <div className="rounded-lg bg-muted/60 p-1.5">
                        <div className="text-[10px] text-muted-foreground font-bold">{isAr ? 'آجل' : 'Credit'}</div>
                        <div className="font-black text-sm text-amber-700" dir="ltr">{fmt(sessStats.credit_sales)}</div>
                      </div>
                    </div>
                    {(sessStats.families || []).length > 0 && (
                      <div className="space-y-0.5" data-testid="session-families">
                        <div className="text-[11px] font-bold text-muted-foreground">{isAr ? 'المبيعات حسب العائلة' : 'Ventes par famille'}</div>
                        {sessStats.families.map(f => (
                          <div key={f.family} className="flex items-center justify-between gap-2 text-xs border-b border-dashed pb-0.5">
                            <span className="font-bold flex-1">{isAr ? (f.family_ar || f.family) : f.family}</span>
                            <span dir="ltr" className="text-muted-foreground">×{fmt(f.qty)}</span>
                            <b dir="ltr">{fmt(f.amount)}</b>
                          </div>
                        ))}
                      </div>
                    )}
                    <div className="space-y-0.5 text-xs" data-testid="session-costs">
                      <div className="text-[11px] font-bold text-muted-foreground">{isAr ? 'التكاليف التشغيلية (بلا احتساب مزدوج)' : 'Couts opérationnels'}</div>
                      <div className="flex justify-between"><span>{isAr ? 'تكلفة البضاعة المباعة' : 'Cout marchandises'}</span><b dir="ltr">{fmt(sessStats.cogs)}</b></div>
                      <div className="flex justify-between"><span>{isAr ? 'المصاريف التشغيلية (غير العمالية)' : 'Depenses non-salaires'}</span><b dir="ltr">{fmt(sessStats.operating_expenses ?? sessStats.expenses_total)}</b></div>
                      {(sessStats.expenses_by_category || []).map(c => (
                        <div key={c.category} className="flex justify-between pr-3 text-muted-foreground"><span>· {c.category}</span><span dir="ltr">{fmt(c.amount)}</span></div>
                      ))}
                      <div className="flex justify-between"><span>{isAr ? 'أجور الحضور (محسوبة بفترة الأجر)' : 'Salaires du personnel'}</span><b dir="ltr">{fmt(sessStats.wages)}</b></div>
                      {(sessStats.wages_workers || []).map(w => (
                        <div key={w.worker_id} className="flex justify-between pr-3 text-muted-foreground"><span>· {w.name}</span><span dir="ltr">{fmt(w.amount)}</span></div>
                      ))}
                    </div>
                    <div className={`rounded-lg p-2 text-center font-black ${Number(sessStats.profit) >= 0 ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300' : 'bg-red-100 text-red-700 dark:bg-red-950 dark:text-red-300'}`} data-testid="session-profit" data-value={Number(sessStats.profit || 0).toFixed(2)}>
                      <div>{isAr ? 'الربح التشغيلي التقديري للحصة' : 'Resultat operationnel'}: <span dir="ltr">{fmt(sessStats.profit)} {isAr ? 'دج' : 'DA'}</span></div>
                      <div className="text-[10px] font-normal opacity-80 mt-0.5">{isAr ? 'المبيعات − تكلفة البضاعة − المصاريف غير العمالية − أجور الحضور' : 'Ventes − coût − dép. − salaires'}</div>
                    </div>
                    <div className="rounded-lg border bg-blue-50/40 dark:bg-blue-950/20 p-2 space-y-0.5 text-xs" data-testid="session-cash-flow">
                      <div className="text-[11px] font-bold text-blue-800 dark:text-blue-300">{isAr ? 'حركة الصندوق النقدية (منفصلة عن الربح)' : 'Flux de caisse'}</div>
                      <div className="flex justify-between"><span>{isAr ? 'المحصّل نقدًا من المبيعات' : 'Encaissé cash'}</span><b dir="ltr">{fmt(sessStats.cash_sales)}</b></div>
                      <div className="flex justify-between"><span>{isAr ? 'كل المصاريف المدفوعة (شاملة أجور وسلف العمال)' : 'Sorties dépenses'}</span><b dir="ltr">−{fmt(sessStats.expenses_total)}</b></div>
                      {Number(sessStats.worker_cash_expenses) > 0 && (
                        <div className="flex justify-between pr-2 text-muted-foreground text-[11px]"><span>{isAr ? 'منها أجور وسلف مدفوعة للعمال' : 'dont salaires/avances'}</span><span dir="ltr">{fmt(sessStats.worker_cash_expenses)}</span></div>
                      )}
                      <div className="flex justify-between"><span>{isAr ? 'المشتريات المدفوعة (تُباع لاحقًا)' : 'Achats payés (stock)'}</span><b dir="ltr">−{fmt(sessStats.purchases_paid)}</b></div>
                      <div className="flex justify-between border-t pt-1 font-black text-blue-800 dark:text-blue-200"><span>{isAr ? 'صافي حركة الصندوق' : 'Solde flux'}</span><span dir="ltr" data-testid="session-net-cash" data-value={Number(sessStats.net_cash_movement || 0).toFixed(2)}>{fmt(sessStats.net_cash_movement ?? (sessStats.cash_sales - sessStats.expenses_total - (sessStats.purchases_paid || 0)))} دج</span></div>
                    </div>
                  </div>
                )}
                {sessStats?.expected_cash != null && (
                  <div className="text-xs text-center bg-blue-50 dark:bg-blue-950/40 rounded-lg py-1.5 font-bold text-blue-800 dark:text-blue-200" data-testid="pos-expected-cash-hint">
                    {isAr ? `المتوقع في الصندوق: ${fmt(sessStats.expected_cash)} دج — عدّ الصندوق الفعلي وعدّل الرقم إن لزم` : `Attendu en caisse: ${fmt(sessStats.expected_cash)} DA`}
                  </div>
                )}
                <Input value={sessCash} onChange={e => setSessCash(e.target.value.replace(/[^0-9.]/g, ''))}
                  placeholder={isAr ? 'المبلغ الفعلي المعدود عند الغلق (دج)' : 'Montant compte'} inputMode="decimal" dir="ltr" className="text-center font-bold h-12 text-lg" data-testid="session-closing-cash" />
                <Input value={sessNotes} onChange={e => setSessNotes(e.target.value)}
                  placeholder={isAr ? 'ملاحظة (اختياري)' : 'Note'} data-testid="session-notes" />
                <label className="flex items-center justify-between border rounded-lg px-3 py-2">
                  <span className="font-bold text-sm">{isAr ? 'تحويل الحصيلة إلى الخزنة' : 'Verser au coffre'}</span>
                  <input type="checkbox" checked={sessTransfer} className="h-5 w-5" data-testid="session-transfer"
                    onChange={e => setSessTransfer(e.target.checked)} />
                </label>
                <Button className="w-full min-h-[48px] text-base bg-red-600 hover:bg-red-700 text-white" disabled={sessBusy}
                  onClick={closeSession} data-testid="session-close-btn">
                  {isAr ? 'غلق الحصة' : 'Cloturer la session'}
                </Button>
              </div>
            ) : (
              <div className="space-y-3">
                <p className="text-sm text-muted-foreground text-center">{isAr ? 'لا توجد حصة مفتوحة حاليًا — افتح حصة جديدة في أي وقت.' : 'Aucune session ouverte.'}</p>
                <Input value={sessCash} onChange={e => setSessCash(e.target.value.replace(/[^0-9.]/g, ''))}
                  placeholder={isAr ? 'رصيد الافتتاح — المبلغ في الصندوق (دج)' : 'Fond de caisse'} inputMode="decimal" dir="ltr" className="text-center font-bold h-12 text-lg" data-testid="session-opening-cash" />
                <Button className="w-full min-h-[48px] text-base bg-emerald-600 hover:bg-emerald-700 text-white" disabled={sessBusy}
                  onClick={openSession} data-testid="session-open-btn">
                  {isAr ? 'فتح حصة العمل' : 'Ouvrir la session'}
                </Button>
              </div>
            )}
            <Button variant="outline" className="w-full mt-3 min-h-[44px] font-bold"
              onClick={() => { setSessOpen(false); navigate('/daily-sessions?tab=all-sessions&status=all'); }}
              data-testid="session-history-link">
              <History className="h-4 w-4 ml-1" />{isAr ? 'عرض كل الحصص المغلقة والمفتوحة ومعطياتها' : 'Toutes les sessions'}
            </Button>
          </DialogContent>
        </Dialog>

        {/* p633: حوار تقرير المبيعات — يومي / أسبوعي / شهري / مخصص بالتاريخ والوقت */}
        <Dialog open={salesOpen} onOpenChange={setSalesOpen}>
          <DialogContent dir="rtl" className="max-w-2xl max-h-[90vh] overflow-y-auto" data-testid="sales-report-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2"><BarChart3 className="h-5 w-5" />{isAr ? 'تقرير المبيعات' : 'Rapport des ventes'}</DialogTitle>
            </DialogHeader>
            <div className="space-y-3">
              <div className="grid grid-cols-3 sm:grid-cols-5 gap-1.5" data-testid="sales-range-presets">
                {[['today', isAr ? 'اليوم' : "Aujourd'hui"], ['yesterday', isAr ? 'الأمس' : 'Hier'], ['week', isAr ? 'الأسبوع' : 'Semaine'], ['month', isAr ? 'هذا الشهر' : 'Ce mois'], ['custom', isAr ? 'تخصيص التاريخ' : 'Dates']].map(([k, lbl]) => (
                  <Button key={k} size="sm" variant={salesRange === k ? 'default' : 'outline'} className="min-h-[44px] font-bold text-xs"
                    data-testid={`sales-range-${k}`}
                    onClick={() => {
                      setSalesRange(k);
                      if (k === 'custom') {
                        if (!salesFrom) setSalesFrom(localDateKey());
                        if (!salesTo) setSalesTo(localDateKey());
                      } else fetchSalesReport(k, '', '');
                    }}>
                    {lbl}
                  </Button>
                ))}
              </div>
              {salesRange === 'custom' && (
                <div className="flex items-end gap-2 flex-wrap rounded-lg border p-2" data-testid="sales-custom-row">
                  <label className="text-xs font-bold">{isAr ? 'من' : 'Du'}<Input type="date" value={salesFrom} onChange={e => setSalesFrom(e.target.value)} className="h-10 w-40 mt-1" dir="ltr" data-testid="sales-from" /></label>
                  <label className="text-xs font-bold">{isAr ? 'إلى' : 'Au'}<Input type="date" value={salesTo} onChange={e => setSalesTo(e.target.value)} className="h-10 w-40 mt-1" dir="ltr" data-testid="sales-to" /></label>
                  <Button size="sm" className="min-h-[40px]" disabled={salesBusy || !salesFrom || !salesTo}
                    onClick={() => fetchSalesReport('custom', salesFrom, salesTo)} data-testid="sales-custom-apply">
                    {isAr ? 'عرض' : 'Voir'}
                  </Button>
                </div>
              )}
              {salesData?.fromKey && <p className="text-xs text-muted-foreground font-bold" data-testid="sales-period-label">{salesData.fromKey} — {salesData.toKey}</p>}
              {salesBusy ? (
                <p className="text-center text-muted-foreground py-6">{isAr ? 'جارٍ التحميل…' : 'Chargement...'}</p>
              ) : salesData && (
                <>
                  <div className="grid grid-cols-2 md:grid-cols-4 gap-2" data-testid="sales-summary">
                    <div className="rounded-xl border p-2.5 text-center">
                      <div className="text-[11px] font-bold text-muted-foreground">{isAr ? 'عدد المبيعات' : 'Ventes'}</div>
                      <div className="text-lg font-black" dir="ltr" data-testid="sales-count">{salesData.count}</div>
                    </div>
                    <div className="rounded-xl border-2 border-primary/50 bg-primary/5 p-2.5 text-center">
                      <div className="text-[11px] font-bold text-muted-foreground">{isAr ? 'الإجمالي' : 'Total'}</div>
                      <div className="text-lg font-black text-primary" dir="ltr" data-testid="sales-total">{fmt(salesData.total)}</div>
                    </div>
                    <div className="rounded-xl border p-2.5 text-center">
                      <div className="text-[11px] font-bold text-muted-foreground">{isAr ? 'كاش' : 'Especes'}</div>
                      <div className="text-lg font-black text-emerald-600" dir="ltr" data-testid="sales-cash">{fmt(salesData.cash)}</div>
                    </div>
                    <div className="rounded-xl border p-2.5 text-center">
                      <div className="text-[11px] font-bold text-muted-foreground">{isAr ? 'آجل (متبقٍ)' : 'Credit'}</div>
                      <div className="text-lg font-black text-orange-600" dir="ltr" data-testid="sales-credit">{fmt(salesData.credit)}</div>
                    </div>
                  </div>
                  <div className="rounded-xl border max-h-72 overflow-y-auto divide-y" data-testid="sales-list">
                    {salesData.list.length === 0 && (
                      <p className="text-center text-muted-foreground py-6" data-testid="sales-empty">{isAr ? 'لا مبيعات في هذه الفترة' : 'Aucune vente'}</p>
                    )}
                    {salesData.list.map(s => (
                      <div key={s.id} className="flex items-center gap-2 px-3 py-2 text-sm">
                        <span className="font-bold" dir="ltr">{s.code || ('#' + String(s.id || '').slice(-6))}</span>
                        <span className="text-xs text-muted-foreground" dir="ltr">{hhmm(s.created_at)} · {new Date(s.created_at).toLocaleDateString('fr-DZ')}</span>
                        <Badge variant="outline" className="text-[10px]">{s.payment_method === 'cash' ? (isAr ? 'كاش' : 'Cash') : (s.payment_method || '-')}</Badge>
                        <span className="mr-auto font-black" dir="ltr">{fmt(s.total)} {isAr ? 'دج' : 'DA'}</span>
                      </div>
                    ))}
                  </div>
                </>
              )}
            </div>
          </DialogContent>
        </Dialog>
      </div>
    </Layout>
  );
}
