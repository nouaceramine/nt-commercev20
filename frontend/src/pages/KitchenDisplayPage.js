import { useState, useEffect, useCallback, useRef } from "react";
import { Card, CardContent } from "../components/ui/card";
import { Button } from "../components/ui/button";
import { Badge } from "../components/ui/badge";
import { Clock, ChefHat, CheckCircle2, RefreshCw, Printer, Volume2, VolumeX, Download, LogOut } from "lucide-react";  // p338+p381+p390+p597
import { useAuth } from "../contexts/AuthContext";  // p597
import apiClient from "../lib/apiClient";
import { startRealtime, onEvent, stopRealtime } from "../lib/realtime";
import { toast } from "sonner";

// p306: شاشة مطبخ حية (KDS) — 3 أعمدة حسب الحالة + تحديث لحظي عبر SSE
const COLS = [
  { status: "pending", label: "جديد", color: "text-amber-600" },
  { status: "preparing", label: "قيد التحضير", color: "text-blue-600" },
  { status: "served", label: "مُسلَّم (آخر 4 ساعات)", color: "text-emerald-600" },
];
// p338: هوية مصدر الطلب — تُفرّق QR الزبون عن النادل والكاشير والتوصيل والمطبخ
const SRC = {
  qr: { label: "QR زبون", cls: "bg-sky-600" },
  waiter: { label: "نادل", cls: "bg-violet-600" },
  pos: { label: "كاشير", cls: "bg-neutral-600" },
  kitchen: { label: "مطبخ", cls: "bg-emerald-700" },
  delivery: { label: "توصيل", cls: "bg-orange-600" },
};
const SRC_FILTERS = [
  { v: "all", label: "كل المصادر" },
  { v: "qr", label: "QR" },
  { v: "pos", label: "كاشير" },
  { v: "waiter", label: "نادل" },
  { v: "delivery", label: "توصيل" },
  { v: "kitchen", label: "مطبخ" },
];

const elapsedMin = (iso) => {
  if (!iso) return 0;
  const m = (Date.now() - new Date(iso).getTime()) / 60000;
  return Math.max(0, Math.floor(m));
};
export default function KitchenDisplayPage() {
  const { isCook, logout, user } = useAuth();  // p597
  // p602+p656: المسار المقسّم متاح للكاشير والطباخ؛ المنيو العمومي احتياط عند التعذر
  const [prodMap, setProdMap] = useState({});
  useEffect(() => {
    let dead = false;
    (async () => {
      let list = [];
      try {
        const r = await apiClient.get('/products/paginated?page=1&page_size=1000');
        list = (r.data && r.data.items) || r.data || [];
      } catch (_e) {
        try {
          const tid = user?.tenant_id;
          if (tid) {
            const r2 = await fetch(`/api/restaurant/public/menu-board/${tid}`);
            if (r2.ok) list = ((await r2.json()).items || []).map(x => ({ id: x.id, name_ar: x.name_ar, name: x.name }));
          }
        } catch (_e2) { /* صامت */ }
      }
      if (dead) return;
      const m = {};
      for (const p of (Array.isArray(list) ? list : [])) m[p.id] = p.name_ar || p.name || '';
      setProdMap(m);
    })();
    return () => { dead = true; };
  }, [user?.tenant_id]);
  const kn = (it) => prodMap[it.product_id] || it.product_name || '';  // p602
  const km = (m) => (m.product_id && prodMap[m.product_id]) || m.option || '';  // p602
  const kr = (r) => (r.product_id && prodMap[r.product_id]) || r.name_ar || r.name || '';  // p621: «بدون»
  const [orders, setOrders] = useState([]);
  const [loading, setLoading] = useState(true);
  const [, setTick] = useState(0);
  const timer = useRef(null);
  // p338: طبع تلقائي + فلتر المصدر + تذكرة الطبع
  const [autoPrint, setAutoPrint] = useState(() => localStorage.getItem("kds_autoprint") === "1");
  const [soundOn, setSoundOn] = useState(() => localStorage.getItem("kds_sound") !== "0");  // p381
  // D2: طابعة المطبخ الحرارية (ESC/POS عبر الشبكة)
  const [kpOpen, setKpOpen] = useState(false);
  const [kp, setKp] = useState({ enabled: false, mode: "direct", host: "", port: 9100, auto_print: false, encoding: "cp1256", width: 42, copies: 1, store_name: "" });
  const [kpAgent, setKpAgent] = useState(null);  // p623: حالة وكيل الطباعة
  const [kpBusy, setKpBusy] = useState(false);
  const fetchKp = async () => {
    try {
      const r = await apiClient.get("/kitchen-print/settings");
      setKp((prev) => ({ ...prev, ...(r.data?.kitchen_printer || {}) }));
      setPrinters(r.data?.printers || []);  // p640
    } catch (_e) {}
    fetchKpStatus();
    fetchKpFamilies();  // p640
  };
  // p623: حالة وكيل الطباعة المحلي (متصل/غير متصل + المهام)
  const fetchKpStatus = async () => {
    try { const r = await apiClient.get("/kitchen-print/agent/status"); setKpAgent(r.data || null); } catch (_e) { setKpAgent(null); }
  };
  const retryFailedKp = async () => {
    setKpBusy(true);
    try {
      const r = await apiClient.post("/kitchen-print/agent/retry-failed");
      toast.success(`أُعيد ${r.data?.retried ?? 0} مهمة إلى قائمة الانتظار`);
      fetchKpStatus();
    } catch (_e) { toast.error("تعذّرت إعادة المحاولة"); }
    setKpBusy(false);
  };
  const saveKp = async () => {
    setKpBusy(true);
    try {
      await apiClient.put("/kitchen-print/settings", kp);
      toast.success("حُفظت إعدادات طابعة المطبخ");
    } catch (e) { toast.error(e?.response?.data?.detail ? JSON.stringify(e.response.data.detail) : "تعذر الحفظ"); }
    setKpBusy(false);
  };
  const testKp = async () => {
    setKpBusy(true);
    try {
      await apiClient.post("/kitchen-print/test");
      toast.success("أُرسلت تذكرة الاختبار للطابعة");
    } catch (e) { toast.error(typeof e?.response?.data?.detail === "string" ? e.response.data.detail : "فشلت الطباعة التجريبية"); }
    setKpBusy(false);
  };
  // p640: طابعات إضافية — أقسام (توجيه حسب العائلات) + كاشير (وصل الزبون)
  const [printers, setPrinters] = useState([]);
  const [kpFamilies, setKpFamilies] = useState([]);
  const fetchKpFamilies = async () => {
    try { const r = await apiClient.get("/product-families"); setKpFamilies(Array.isArray(r.data) ? r.data : []); } catch (_e) {}
  };
  const addPrinter = () => setPrinters((ps) => [...ps, { id: "", name: "", role: "section", host: "", port: 9100, families: [], copies: 1, enabled: true }]);
  const updPrinter = (i, patch) => setPrinters((ps) => ps.map((p, j) => (j === i ? { ...p, ...patch } : p)));
  const delPrinter = (i) => setPrinters((ps) => ps.filter((_, j) => j !== i));
  const savePrinters = async () => {
    setKpBusy(true);
    try {
      const r = await apiClient.put("/kitchen-print/printers", { printers });
      setPrinters(r.data?.printers || []);
      toast.success("حُفظت الطابعات الإضافية");
    } catch (e) { toast.error(e?.response?.data?.detail ? JSON.stringify(e.response.data.detail) : "تعذر حفظ الطابعات"); }
    setKpBusy(false);
  };
  const testPrinter = async (p) => {
    if (!p.id) { toast.error("احفظ الطابعات أولًا ثم اختبرها"); return; }
    setKpBusy(true);
    try {
      await apiClient.post(`/kitchen-print/printers/${p.id}/test`);
      toast.success(`أُرسلت تذكرة اختبار إلى «${p.name}»`);
    } catch (e) { toast.error(typeof e?.response?.data?.detail === "string" ? e.response.data.detail : "فشلت الطباعة التجريبية"); }
    setKpBusy(false);
  };
  const [srcFilter, setSrcFilter] = useState("all");
  // p473: بحث أرشيف المطبخ
  const [kdsQuery, setKdsQuery] = useState("");
  const [searching, setSearching] = useState(false);
  const [stats, setStats] = useState(null);  // p363: شريط أداء المطبخ
  const [ticket, setTicket] = useState(null);
  const [exportOpen, setExportOpen] = useState(false);  // p478
  const [statsMenuOpen, setStatsMenuOpen] = useState(false);  // p478

  const printOrder = useCallback(async (orderId) => {
    try {
      const res = await apiClient.get("/restaurant/kitchen-orders?all=1&limit=5000");
      const o = (res.data || []).find((x) => x.id === orderId && !x.needs_approval);  // p644: طلبات QR تنتظر موافقة الكاشير — لا تُطبع/تُعرض هنا
      if (!o) return;
      setTicket(o);
      setTimeout(() => { try { window.print(); } catch (_e) {} }, 400);
    } catch (_e) { /* الطبع التلقائي صامت */ }
  }, []);

  // p381: نغمة تنبيه المطبخ — WebAudio ثنائية النبرة، بلا ملفات صوتية
  const beep = useCallback(() => {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      [880, 1320].forEach((f, i) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.connect(gain); gain.connect(ctx.destination);
        osc.frequency.value = f; osc.type = "sine";
        const t0 = ctx.currentTime + i * 0.18;
        gain.gain.setValueAtTime(0.15, t0);
        gain.gain.exponentialRampToValueAtTime(0.001, t0 + 0.16);
        osc.start(t0); osc.stop(t0 + 0.16);
      });
      setTimeout(() => { try { ctx.close(); } catch (_e) {} }, 800);
    } catch (_e) { /* الصوت غير متاح في هذا المتصفح */ }
  }, []);

  // p386: نغمة تصعيد المتأخرات — ثلاثية تصاعدية تميّزها عن نغمة الطلب الجديد
  const lateBeep = useCallback(() => {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      [660, 880, 1320].forEach((f, i) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.connect(gain); gain.connect(ctx.destination);
        osc.frequency.value = f; osc.type = "sine";
        const t0 = ctx.currentTime + i * 0.16;
        gain.gain.setValueAtTime(0.18, t0);
        gain.gain.exponentialRampToValueAtTime(0.001, t0 + 0.15);
        osc.start(t0); osc.stop(t0 + 0.15);
      });
      setTimeout(() => { try { ctx.close(); } catch (_e) {} }, 900);
    } catch (_e) { /* الصوت غير متاح في هذا المتصفح */ }
  }, []);
  const lateAlerted = useRef(new Set());  // طلبات نُبّه عنها — لا تكرار

  const toggleAutoPrint = () => {
    const v = !autoPrint;
    setAutoPrint(v);
    localStorage.setItem("kds_autoprint", v ? "1" : "0");
    toast.success(v ? "الطبع التلقائي مفعّل — كل طلب جديد يُطبع فورًا" : "الطبع التلقائي متوقف");
  };
  const isRecentServedOrder = (o) => { const t = Date.parse(o?.updated_at || o?.created_at || "") || 0; return t > 0 && (Date.now() - t) <= 4 * 3600 * 1000; };

  const fetchOrders = useCallback(async () => {
    try {
      const res = await apiClient.get("/restaurant/kitchen-orders?limit=2000&kds=1");  // p671: لا اقتطاع صامت عند 200 طلب
      setOrders((res.data || []).filter(x => !x.needs_approval));  // p644: طلبات QR تنتظر الموافقة في POS أولًا
      apiClient.get("/restaurant/kitchen-stats?days=1").then(r => setStats(r.data)).catch(() => {});  // p363
    } catch (_e) { /* عرض خفيف: لا إزعاج عند فشل جلب دوري */ }
    finally { setLoading(false); }
  }, []);

  // p473: بحث في أرشيف الطلبات (all=1) بالرمز/الطاولة/الزبون/الهاتف — المسح يعيد العرض الحي
  const runKdsSearch = async () => {
    if (!kdsQuery.trim()) { setSearching(false); fetchOrders(); return; }
    try {
      const res = await apiClient.get(`/restaurant/kitchen-orders?all=1&search=${encodeURIComponent(kdsQuery.trim())}`);
      setOrders((res.data || []).filter(x => !x.needs_approval));  // p644
      setSearching(true);
    } catch (_e) { toast.error("تعذر البحث"); }
  };
  const clearKdsSearch = () => { setKdsQuery(""); setSearching(false); fetchOrders(); };
  useEffect(() => {
    fetchOrders();
    startRealtime();
    const un1 = onEvent("kitchen_order.created", (payload) => {
      fetchOrders();
      if (autoPrint && payload?.order_id) printOrder(payload.order_id);  // p338
      // p381: تنبيه لحظي عند وصول طلب جديد — نغمة + منبثق قصير
      if (localStorage.getItem("kds_sound") !== "0") {
        beep();
        toast.success(`طلب جديد${payload?.code ? " " + payload.code : ""}${payload?.table_name ? " — " + payload.table_name : ""}`, { duration: 5000 });
      }
    });
    const un2 = onEvent("kitchen_order.updated", fetchOrders);
    const poll = setInterval(fetchOrders, 15000);
    timer.current = setInterval(() => setTick((t) => t + 1), 30000);
    return () => { un1 && un1(); un2 && un2(); clearInterval(poll); clearInterval(timer.current); stopRealtime(); };
  }, [fetchOrders, autoPrint, printOrder, beep]);  // p338+p381

  // p386: تصعيد صوتي للطلبات المتأخرة — كل طلب يتجاوز 15د بلا تقديم يُنبّه عنه مرة واحدة
  useEffect(() => {
    const ids = new Set();
    const fresh = [];
    (orders || []).forEach((o) => {
      if (o.status === "served" || o.status === "cancelled") return;
      if (elapsedMin(o.created_at) >= 15) {
        ids.add(o.id);
        if (!lateAlerted.current.has(o.id)) fresh.push(o);
      }
    });
    lateAlerted.current.forEach((id) => { if (!ids.has(id)) lateAlerted.current.delete(id); });
    if (!fresh.length) return;
    fresh.forEach((o) => lateAlerted.current.add(o.id));
    if (localStorage.getItem("kds_sound") === "0") return;
    lateBeep();
    toast.error(`طلب متأخر ≥15د${fresh[0]?.code ? " — " + fresh[0].code : ""}${fresh.length > 1 ? ` (+${fresh.length - 1})` : ""}`, { duration: 9000 });
    console.info("kds-late-escalation", fresh.map((o) => o.id).join(","));
  }, [orders, lateBeep]);
  const setStatus = async (o, status) => {
    try {
      await apiClient.put(`/restaurant/kitchen-orders/${o.id}/status`, { status });
      fetchOrders();
    } catch (e) { toast.error(e.response?.data?.detail || "تعذر تحديث الحالة"); }
  };
  // p671: إلغاء موحّد — المدفوع يمرّ عبر مسار عكس الفاتورة بدل PUT /status المرفوض
  const cancelOrderKds = async (o) => {
    try {
      if (o.payment_status === "paid" || o.payment_status === "partial") {
        if (!window.confirm(`الطلب ${o.code} مدفوع — إلغاؤه يعكس فاتورته ويسترجع المخزون تلقائيًا. متابعة؟`)) return;
        await apiClient.post(`/restaurant/kitchen-orders/${o.id}/cancel`);
      } else {
        await apiClient.put(`/restaurant/kitchen-orders/${o.id}/status`, { status: "cancelled" });
      }
      fetchOrders();
    } catch (e) { toast.error(e.response?.data?.detail || "تعذر إلغاء الطلب"); }
  };

  const markOldServedKds = async () => {
    if (!window.confirm("سيتم تمييز الطلبات المدفوعة الأقدم من ساعتين كمُسلَّمة لإخراجها من الشاشة — دون لمس أي فاتورة أو مبلغ. متابعة؟")) return;
    try {
      const r = await apiClient.post("/restaurant/kitchen-orders/mark-served-bulk", { older_than_minutes: 120 });
      toast.success(`تم تمييز ${r.data?.modified || 0} طلب قديم كمُسلَّم`);
      fetchOrders();
    } catch (e) { toast.error(e.response?.data?.detail || "تعذر التحديث"); }
  };

  // p390: تحميل تقرير أداء المطبخ PDF (نفس فترة شريط الإحصاءات: اليوم)
  const downloadStatsPdf = async () => {
    try {
      const res = await apiClient.get("/restaurant/kitchen-stats.pdf?days=1", { responseType: "blob" });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement("a");
      a.href = url;
      a.download = "kitchen-stats-1d.pdf";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error("تعذر تحميل PDF"); }
  };
  // p405: تصدير أداء المطبخ CSV (BOM عربي لـ Excel — نفس فترة زر PDF: اليوم)
  const downloadStatsCsv = async () => {
    try {
      const res = await apiClient.get("/restaurant/kitchen-stats.csv?days=1", { responseType: "blob" });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement("a");
      a.href = url;
      a.download = "kitchen-stats-1d.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error("تعذر تحميل CSV"); }
  };
  // p456: حمل المطبخ حسب الساعة CSV (BOM عربي لـ Excel — آخر 30 يومًا)
  const downloadLoadCsv = async () => {
    try {
      const res = await apiClient.get("/restaurant/kitchen-load.csv?days=30", { responseType: "blob" });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement("a");
      a.href = url;
      a.download = "kitchen-load-30d.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error("تعذر تحميل CSV"); }
  };

  // p438: تقرير الإلغاءات اليومي CSV (BOM عربي لـ Excel — آخر 30 يومًا)
  const downloadCxlCsv = async () => {
    try {
      const res = await apiClient.get("/restaurant/cancellations.csv?days=30", { responseType: "blob" });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement("a");
      a.href = url;
      a.download = "cancellations-30d.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error("تعذر تحميل CSV"); }
  };

  // p426: أرشيف طلبات المطبخ CSV (BOM عربي لـ Excel — آخر 7 أيام)
  const downloadOrdersCsv = async () => {
    try {
      const res = await apiClient.get("/restaurant/kitchen-orders.csv?days=7", { responseType: "blob" });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement("a");
      a.href = url;
      a.download = "kitchen-orders-7d.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error("تعذر تحميل CSV"); }
  };
  return (
    <div className="min-h-screen bg-background p-4 space-y-4" dir="rtl" data-testid="kds-page">
      {/* p597: الطباخ — زر خروج من الشاشة المعزولة */}
      {isCook && (
        <button onClick={logout} title="خروج" data-testid="cook-logout"
          className="fixed top-3 left-3 z-50 p-2 rounded-lg bg-black/50 text-white hover:bg-black/70 shadow">
          <LogOut className="h-5 w-5" />
        </button>
      )}
      <div className="flex items-center justify-between flex-wrap gap-2">
        <h1 className="text-2xl font-bold flex items-center gap-2"><ChefHat className="h-7 w-7" /> شاشة المطبخ</h1>
        <div className="hidden lg:flex items-center gap-2 flex-wrap">
          {/* p338: فلترة حسب مصدر الطلب */}
          <div className="flex gap-1">
            {SRC_FILTERS.map((f) => (
              <Button key={f.v} size="sm" variant={srcFilter === f.v ? "default" : "outline"}
                onClick={() => setSrcFilter(f.v)} data-testid={`kds-src-${f.v}`}>
                {f.label}
              </Button>
            ))}
          </div>
          <Button variant={autoPrint ? "default" : "outline"} size="sm" onClick={toggleAutoPrint} data-testid="kds-autoprint">
            <Printer className="h-4 w-4 ml-1" /> {autoPrint ? "الطبع التلقائي: مفعّل" : "الطبع التلقائي: متوقف"}
          </Button>
          <Button variant={soundOn ? "default" : "outline"} size="sm" data-testid="kds-sound-toggle"
            onClick={() => { const v = !soundOn; setSoundOn(v); localStorage.setItem("kds_sound", v ? "1" : "0"); toast.success(v ? "التنبيه الصوتي مفعّل" : "التنبيه الصوتي متوقف"); }}>
            {soundOn ? <Volume2 className="h-4 w-4 ml-1" /> : <VolumeX className="h-4 w-4 ml-1" />} {soundOn ? "الصوت: مفعّل" : "الصوت: متوقف"}
          </Button>
          <Button variant={kp.enabled ? "default" : "outline"} size="sm" onClick={() => { if (!kpOpen) fetchKp(); setKpOpen(!kpOpen); }} data-testid="kds-printer-btn">
            <Printer className="h-4 w-4 ml-1" /> طابعة{kp.enabled ? ": مفعّلة" : ""}
          </Button>
          <Button variant="outline" size="sm" onClick={fetchOrders} data-testid="kds-refresh">
            <RefreshCw className="h-4 w-4 ml-1" /> تحديث
          </Button>
          <Button variant="outline" size="sm" onClick={markOldServedKds} data-testid="kds-mark-old-served-btn"
            title="إخراج الطلبات المدفوعة القديمة (+ساعتين) من الشاشة دون لمس المبيعات">
            تمييز القديم كمُسلَّم
          </Button>
        </div>
      </div>
      {/* D2: لوحة إعدادات طابعة المطبخ */}
      {kpOpen && (
        <div className="rounded-lg border bg-background p-3 shadow-sm space-y-2 max-w-xl" data-testid="kds-printer-panel">
          <div className="flex items-center justify-between">
            <h3 className="font-bold text-sm">طابعة المطبخ الحرارية (ESC/POS عبر الشبكة)</h3>
            <Button variant="ghost" size="sm" onClick={() => setKpOpen(false)}>✕</Button>
          </div>
          <div className="grid grid-cols-2 gap-2 text-xs">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={kp.enabled} onChange={(e) => setKp({ ...kp, enabled: e.target.checked })} data-testid="kp-enabled" />
              مفعّلة
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={kp.auto_print} onChange={(e) => setKp({ ...kp, auto_print: e.target.checked })} data-testid="kp-autoprint" />
              طبع تلقائي عند الطلب
            </label>
            <label className="col-span-2 flex items-center gap-2">
              <span className="w-20">الوضع</span>
              <select className="flex-1 h-9 rounded-md border bg-background px-2" value={kp.mode || "direct"}
                onChange={(e) => setKp({ ...kp, mode: e.target.value })} data-testid="kp-mode">
                <option value="direct">مباشر — الخادم يرسل للطابعة (نفس الشبكة فقط)</option>
                <option value="agent">وكيل محلي — برنامج صغير داخل شبكة المطعم (موصى به)</option>
              </select>
            </label>
            <label className="col-span-2 flex items-center gap-2">
              <span className="w-20">عنوان IP</span>
              <input dir="ltr" className="flex-1 h-9 rounded-md border bg-background px-2" placeholder="192.168.1.50"
                value={kp.host} onChange={(e) => setKp({ ...kp, host: e.target.value })} data-testid="kp-host" />
            </label>
            <label className="flex items-center gap-2">
              <span className="w-14">المنفذ</span>
              <input dir="ltr" type="number" className="flex-1 h-9 rounded-md border bg-background px-2"
                value={kp.port} onChange={(e) => setKp({ ...kp, port: parseInt(e.target.value) || 9100 })} data-testid="kp-port" />
            </label>
            <label className="flex items-center gap-2">
              <span className="w-14">الترميز</span>
              <select className="flex-1 h-9 rounded-md border bg-background px-2" value={kp.encoding}
                onChange={(e) => setKp({ ...kp, encoding: e.target.value })} data-testid="kp-encoding">
                <option value="cp1256">cp1256 (عربي)</option>
                <option value="utf-8">UTF-8</option>
                <option value="cp864">cp864</option>
              </select>
            </label>
            <label className="flex items-center gap-2">
              <span className="w-14">العرض</span>
              <select className="flex-1 h-9 rounded-md border bg-background px-2" value={kp.width}
                onChange={(e) => setKp({ ...kp, width: parseInt(e.target.value) })} data-testid="kp-width">
                <option value={42}>80mm (42)</option>
                <option value={32}>58mm (32)</option>
              </select>
            </label>
            <label className="flex items-center gap-2">
              <span className="w-14">نسخ</span>
              <input dir="ltr" type="number" min="1" max="3" className="flex-1 h-9 rounded-md border bg-background px-2"
                value={kp.copies} onChange={(e) => setKp({ ...kp, copies: Math.min(3, Math.max(1, parseInt(e.target.value) || 1)) })} data-testid="kp-copies" />
            </label>
          </div>
          {(kp.mode || "direct") === "agent" && (
            <div className="rounded-md border bg-muted/40 p-2 text-xs space-y-1" data-testid="kp-agent-status">
              <div className="flex items-center gap-2">
                <span className={`inline-block w-2 h-2 rounded-full ${kpAgent?.agent_online ? "bg-green-500" : "bg-red-500"}`} />
                {kpAgent?.agent_online ? "الوكيل متصل — الطباعة جاهزة" : "الوكيل غير متصل — شغّل برنامج الوكيل داخل شبكة المطعم"}
                <Button size="sm" variant="ghost" className="h-6 px-2" onClick={fetchKpStatus} data-testid="kp-agent-refresh">↻</Button>
              </div>
              {kpAgent && (
                <div className="flex items-center gap-3 text-muted-foreground">
                  <span>بالانتظار: {kpAgent.pending ?? 0}</span>
                  <span>فاشلة: {kpAgent.failed ?? 0}</span>
                  {(kpAgent.failed ?? 0) > 0 && (
                    <Button size="sm" variant="outline" className="h-6 px-2" onClick={retryFailedKp} disabled={kpBusy} data-testid="kp-retry-failed">إعادة الفاشلة</Button>
                  )}
                </div>
              )}
            </div>
          )}
          {/* p640: طابعات إضافية — توجيه الأقسام حسب العائلات + طابعة كاشير لوصل الزبون */}
          <div className="rounded-md border p-2 space-y-2" data-testid="kp-multi-printers">
            <div className="flex items-center justify-between">
              <h4 className="font-bold text-xs">طابعات إضافية (أقسام المطبخ + كاشير)</h4>
              <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={addPrinter} data-testid="kp-printer-add">+ طابعة</Button>
            </div>
            <p className="text-[11px] text-muted-foreground">
              طابعة «قسم» تستلم فقط أصناف العائلات المحددة لها (مثال: المشاوي لطابعة الشواء)، وطابعة «كاشير» تطبع وصل الزبون بالمجموع عند الدفع. ما لا يطابق أي قسم يُطبع على الطابعة الرئيسية أعلاه.
            </p>
            {printers.map((p, i) => (
              <div key={i} className="rounded-md border bg-muted/30 p-2 space-y-1.5" data-testid={`kp-printer-${i}`}>
                <div className="flex items-center gap-2">
                  <input className="flex-1 h-8 rounded-md border bg-background px-2 text-xs" placeholder="اسم الطابعة (مثال: طابعة المشاوي)"
                    value={p.name} onChange={(e) => updPrinter(i, { name: e.target.value })} data-testid={`kp-printer-name-${i}`} />
                  <select className="h-8 rounded-md border bg-background px-1 text-xs" value={p.role}
                    onChange={(e) => updPrinter(i, { role: e.target.value })} data-testid={`kp-printer-role-${i}`}>
                    <option value="section">قسم</option>
                    <option value="receipt">كاشير</option>
                  </select>
                  <label className="flex items-center gap-1 text-xs whitespace-nowrap">
                    <input type="checkbox" checked={!!p.enabled} onChange={(e) => updPrinter(i, { enabled: e.target.checked })} data-testid={`kp-printer-enabled-${i}`} />
                    مفعّلة
                  </label>
                  <Button size="sm" variant="ghost" className="h-7 px-2 text-red-600" onClick={() => delPrinter(i)} data-testid={`kp-printer-del-${i}`}>✕</Button>
                </div>
                <div className="flex items-center gap-2">
                  <input dir="ltr" className="flex-1 h-8 rounded-md border bg-background px-2 text-xs" placeholder="192.168.3.56"
                    value={p.host} onChange={(e) => updPrinter(i, { host: e.target.value })} data-testid={`kp-printer-host-${i}`} />
                  <input dir="ltr" type="number" className="w-20 h-8 rounded-md border bg-background px-2 text-xs" title="المنفذ"
                    value={p.port} onChange={(e) => updPrinter(i, { port: parseInt(e.target.value) || 9100 })} data-testid={`kp-printer-port-${i}`} />
                  <label className="text-xs text-muted-foreground">نسخ</label>
                  <input dir="ltr" type="number" min="1" max="3" className="w-14 h-8 rounded-md border bg-background px-2 text-xs"
                    value={p.copies} onChange={(e) => updPrinter(i, { copies: Math.min(3, Math.max(1, parseInt(e.target.value) || 1)) })} data-testid={`kp-printer-copies-${i}`} />
                  <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => testPrinter(p)}
                    disabled={kpBusy || !p.id} title={p.id ? "طباعة تجريبية على هذه الطابعة" : "احفظ أولًا"} data-testid={`kp-printer-test-${i}`}>اختبار</Button>
                </div>
                {p.role === "section" && (
                  <div className="flex flex-wrap gap-1" data-testid={`kp-printer-families-${i}`}>
                    {kpFamilies.map((f) => {
                      const on = (p.families || []).includes(f.id);
                      return (
                        <button key={f.id} type="button"
                          onClick={() => updPrinter(i, { families: on ? (p.families || []).filter((x) => x !== f.id) : [...(p.families || []), f.id] })}
                          className={`rounded-full border px-2 py-0.5 text-[11px] transition ${on ? "bg-primary text-primary-foreground border-primary" : "bg-background hover:bg-muted"}`}
                          data-testid={`kp-printer-fam-${i}-${f.id}`}>{f.name_ar || f.name}</button>
                      );
                    })}
                    {kpFamilies.length === 0 && <span className="text-[11px] text-muted-foreground">تحميل العائلات…</span>}
                  </div>
                )}
              </div>
            ))}
            {printers.length > 0 && (
              <Button size="sm" onClick={savePrinters} disabled={kpBusy} data-testid="kp-printers-save">حفظ الطابعات الإضافية</Button>
            )}
          </div>
          <div className="flex gap-2 pt-1">
            <Button size="sm" onClick={saveKp} disabled={kpBusy} data-testid="kp-save">حفظ</Button>
            <Button size="sm" variant="outline" onClick={testKp} disabled={kpBusy} data-testid="kp-test">طباعة تجريبية</Button>
          </div>
        </div>
      )}
      {/* p478: مصدر الطلب وإجراءات الشاشة للموبايل فقط */}
      <div className="lg:hidden flex items-center gap-2 relative">
        <select value={srcFilter} onChange={(e) => setSrcFilter(e.target.value)} data-testid="kds-mobile-src"
          className="h-11 rounded-md border bg-background px-2 text-xs">
          {SRC_FILTERS.map((f) => <option key={f.v} value={f.v}>{f.label}</option>)}
        </select>
        <Button variant="outline" size="sm" className="min-h-[44px]" onClick={() => setExportOpen(!exportOpen)} data-testid="kds-action-menu-btn">إجراءات ▾</Button>
        {exportOpen && (
          <div className="absolute top-12 left-0 z-30 w-56 rounded-lg border bg-background p-2 shadow-lg space-y-1" data-testid="kds-action-menu">
            <Button variant="ghost" size="sm" className="w-full justify-start" onClick={() => { setExportOpen(false); toggleAutoPrint(); }}>
              <Printer className="h-4 w-4 ml-1" />{autoPrint ? "إيقاف الطبع التلقائي" : "تفعيل الطبع التلقائي"}
            </Button>
            <Button variant="ghost" size="sm" className="w-full justify-start" onClick={() => { const v = !soundOn; setSoundOn(v); localStorage.setItem("kds_sound", v ? "1" : "0"); setExportOpen(false); }}>
              {soundOn ? <Volume2 className="h-4 w-4 ml-1" /> : <VolumeX className="h-4 w-4 ml-1" />}{soundOn ? "إيقاف الصوت" : "تفعيل الصوت"}
            </Button>
            <Button variant="outline" size="sm" className="w-full justify-start" onClick={() => { setExportOpen(false); fetchOrders(); }} data-testid="kds-mobile-refresh">
              <RefreshCw className="h-4 w-4 ml-1" />تحديث
            </Button>
          </div>
        )}
      </div>
      {stats && stats.count > 0 && (
        <div className="hidden lg:flex items-center gap-2 flex-wrap text-xs" data-testid="kds-stats">
          <Badge variant="secondary">اليوم: {stats.count} طلب</Badge>
          <Badge variant="secondary" data-testid="kds-stat-wait">انتظار {stats.avg_wait_min} د</Badge>
          <Badge variant="secondary" data-testid="kds-stat-prep">تحضير {stats.avg_prep_min} د</Badge>
          <Badge variant={stats.late_count > 0 ? "destructive" : "secondary"} data-testid="kds-stat-late">متأخر (≥15د): {stats.late_count}</Badge>
          {stats.slowest_dishes?.[0] && (
            <Badge variant="outline" className="border-amber-400 text-amber-700" data-testid="kds-slowest">
              أبطأ طبق: {stats.slowest_dishes[0].name} ({stats.slowest_dishes[0].avg_total_min} د)
            </Badge>
          )}
          <Button variant="outline" size="sm" className="h-6 px-2" data-testid="kds-stats-pdf" onClick={downloadStatsPdf} title="تقرير أداء المطبخ PDF">
            <Download className="h-3.5 w-3.5" />
          </Button>
          <Button variant="outline" size="sm" className="h-6 px-2 text-[10px]" data-testid="kds-stats-csv" onClick={downloadStatsCsv} title="تصدير CSV (Excel)">
            CSV
          </Button>
          <Button variant="outline" size="sm" className="h-6 px-2 text-[10px]" data-testid="kds-load-csv" onClick={downloadLoadCsv} title="حمل المطبخ حسب الساعة CSV (آخر 30 يومًا)">
            حمل
          </Button>
          <Button variant="outline" size="sm" className="h-6 px-2 text-[10px]" data-testid="kds-cancel-csv" onClick={downloadCxlCsv} title="تقرير الإلغاءات CSV (آخر 30 يومًا)">
            إلغاءات
          </Button>
          <Button variant="outline" size="sm" className="h-6 px-2 text-[10px]" data-testid="kds-orders-csv" onClick={downloadOrdersCsv} title="أرشيف الطلبات CSV (آخر 7 أيام)">
            أرشيف
          </Button>
          <input value={kdsQuery} onChange={(e) => setKdsQuery(e.target.value)} data-testid="kds-search-input"
            onKeyDown={(e) => { if (e.key === 'Enter') runKdsSearch(); }}
            className="h-6 px-2 text-[10px] border rounded-md bg-background w-28" placeholder="رمز/طاولة/زبون" title="بحث في أرشيف الطلبات" />
          <Button variant="outline" size="sm" className="h-6 px-2 text-[10px]" data-testid="kds-search-btn" onClick={runKdsSearch} title="بحث في الأرشيف">
            بحث
          </Button>
        </div>
      )}
      {stats && stats.count > 0 && (
        <div className="lg:hidden flex items-center gap-2 flex-wrap text-xs relative" data-testid="kds-mobile-stats">
          <Badge variant="secondary">اليوم: {stats.count} طلب</Badge>
          <Badge variant="secondary">انتظار {stats.avg_wait_min} د</Badge>
          <Badge variant={stats.late_count > 0 ? "destructive" : "secondary"}>متأخر: {stats.late_count}</Badge>
          <Button variant="outline" size="sm" className="min-h-[44px]" onClick={() => setStatsMenuOpen(!statsMenuOpen)} data-testid="kds-export-menu-btn">تقارير/بحث ▾</Button>
          {statsMenuOpen && (
            <div className="absolute top-12 left-0 z-30 w-64 max-h-[70vh] overflow-y-auto rounded-lg border bg-background p-2 shadow-lg space-y-1" data-testid="kds-export-menu">
              <Button variant="ghost" size="sm" className="w-full justify-start" onClick={() => { setStatsMenuOpen(false); downloadStatsPdf(); }}>PDF — أداء المطبخ</Button>
              <Button variant="ghost" size="sm" className="w-full justify-start" onClick={() => { setStatsMenuOpen(false); downloadStatsCsv(); }}>CSV — أداء المطبخ</Button>
              <Button variant="ghost" size="sm" className="w-full justify-start" onClick={() => { setStatsMenuOpen(false); downloadLoadCsv(); }}>CSV — حمل المطبخ</Button>
              <Button variant="ghost" size="sm" className="w-full justify-start" onClick={() => { setStatsMenuOpen(false); downloadCxlCsv(); }}>CSV — الإلغاءات</Button>
              <Button variant="ghost" size="sm" className="w-full justify-start" onClick={() => { setStatsMenuOpen(false); downloadOrdersCsv(); }}>CSV — أرشيف الطلبات</Button>
              <div className="flex gap-1 border-t pt-2">
                <input value={kdsQuery} onChange={(e) => setKdsQuery(e.target.value)} data-testid="kds-mobile-search-input"
                  onKeyDown={(e) => { if (e.key === 'Enter') { setStatsMenuOpen(false); runKdsSearch(); } }}
                  className="h-9 min-w-0 flex-1 px-2 text-xs border rounded-md bg-background" placeholder="رمز/طاولة/زبون" />
                <Button variant="outline" size="sm" onClick={() => { setStatsMenuOpen(false); runKdsSearch(); }} data-testid="kds-mobile-search-btn">بحث</Button>
              </div>
            </div>
          )}
        </div>
      )}
      {searching ? (
        <div className="space-y-2" data-testid="kds-search-results">
          <div className="flex items-center gap-2">
            <p className="text-sm font-semibold">نتائج البحث ({orders.length})</p>
            <Button variant="outline" size="sm" className="h-6 px-2 text-[10px]" data-testid="kds-search-clear" onClick={clearKdsSearch}>مسح</Button>
          </div>
          {orders.length === 0 && <p className="text-xs text-muted-foreground">لا نتائج</p>}
          {orders.map((o) => (
            <div key={o.id} className="border rounded-md p-2 text-xs flex items-center justify-between" data-testid={`kds-sr-${o.id}`}>
              <span>{o.code || o.id} — {o.table_name || o.customer_name || "—"}</span>
              <Badge variant="secondary">{o.status}</Badge>
            </div>
          ))}
        </div>
      ) : loading ? <p className="text-muted-foreground">جارٍ التحميل...</p> : (
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          {COLS.map((col) => {
            const list = orders.filter((o) => o.status === col.status && (srcFilter === 'all' || (o.source || 'pos') === srcFilter) && (col.status !== "served" || isRecentServedOrder(o)));  // p674  // p338
            return (
              <div key={col.status} className="space-y-3" data-testid={`kds-col-${col.status}`}>
                <h2 className={`font-semibold flex items-center gap-2 ${col.color}`}>
                  {col.label} <Badge variant="secondary">{list.length}</Badge>
                </h2>
                {list.length === 0 && <p className="text-xs text-muted-foreground">لا طلبات</p>}
                {list.map((o) => {
                  const mins = elapsedMin(o.created_at);
                  const late = col.status !== "served" && mins >= 15;
                  return (
                    <Card key={o.id} className={late ? "border-destructive" : ""} data-testid={`kds-order-${o.id}`}>
                      <CardContent className="p-3 space-y-2">
                        <div className="flex items-center justify-between">
                          <span className="font-bold">{o.code}</span>
                          <span className={`flex items-center gap-1 text-xs ${late ? "text-destructive font-bold" : "text-muted-foreground"}`}>
                            <Clock className="h-3 w-3" /> {mins} د
                          </span>
                        </div>
                        {/* p338: شارة المصدر + المنشئ + حالة الدفع */}
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span className="text-xs text-muted-foreground">الطاولة: {o.table_name || "—"}</span>
                          <span className={`text-[10px] text-white rounded-full px-2 py-0.5 font-bold ${(SRC[o.source] || SRC.pos).cls}`} data-testid={`kds-source-${o.id}`}>
                            {(SRC[o.source] || SRC.pos).label}{o.created_by && !["QR"].includes(o.created_by) ? `: ${o.created_by}` : ""}
                          </span>
                          {o.payment_status === "unpaid" && (
                            <span className="text-[10px] text-white rounded-full px-2 py-0.5 font-bold bg-red-600" data-testid={`kds-unpaid-${o.id}`}>غير مدفوع</span>
                          )}
                          {o.payment_status === "paid" && (
                            <span className="text-[10px] text-white rounded-full px-2 py-0.5 font-bold bg-emerald-600" data-testid={`kds-paid-${o.id}`}>مدفوع</span>
                          )}
                          {o.payment_status === "partial" && (
                            <span className="text-[10px] text-white rounded-full px-2 py-0.5 font-bold bg-amber-500" data-testid={`kds-partial-${o.id}`}>مدفوع جزئياً</span>
                          )}
                        </div>
                        <ul className="text-sm space-y-0.5">
                          {(o.items || []).map((it, i) => (
                            <li key={i} className="flex justify-between gap-2 border-b border-dashed last:border-0 pb-1">
                              <span>
                                {kn(it)}
                                {/* p338: الإضافات بأخضر والحذوفات/الملاحظات بأحمر — يراها الطاهي بوضوح */}
                                {(it.modifiers || []).length > 0 && (
                                  <span className="block text-xs font-bold text-emerald-700" data-testid={`kds-mods-${o.id}-${i}`}>
                                    {(it.modifiers || []).map((m) => `+ ${km(m)}`).join(" · ")}
                                  </span>
                                )}
                                {/* p621: «بدون» — المحذوفات بأحمر صريح كي لا يضعها الطاهي */}
                                {(it.removed_ingredients || []).length > 0 && (
                                  <span className="block text-xs font-black text-red-700" data-testid={`kds-removed-${o.id}-${i}`}>
                                    🚫 بدون: {(it.removed_ingredients || []).map((r) => kr(r)).join(" · ")}
                                  </span>
                                )}
                                {it.note && (
                                  <span className="block text-xs font-bold text-red-600" data-testid={`kds-note-${o.id}-${i}`}>ملاحظة: {it.note}</span>
                                )}
                              </span>
                              <span className="font-mono">×{it.quantity}</span>
                            </li>
                          ))}
                        </ul>
                        {o.notes && <p className="text-xs text-amber-700 bg-amber-50 rounded p-1">{o.notes}</p>}
                        <div className="flex gap-2 pt-1">
                          {col.status === "pending" && (
                            <Button className="flex-1 min-h-[44px]" onClick={() => setStatus(o, "preparing")} data-testid={`kds-start-${o.id}`}>بدء التحضير</Button>
                          )}
                          {col.status === "preparing" && (
                            <Button className="flex-1 min-h-[44px] bg-emerald-600 hover:bg-emerald-700" onClick={() => setStatus(o, "served")} data-testid={`kds-ready-${o.id}`}>
                              <CheckCircle2 className="h-4 w-4 ml-1" /> جاهز
                            </Button>
                          )}
                          {col.status !== "served" && (
                            <Button variant="outline" className="min-h-[44px]" onClick={() => cancelOrderKds(o)} data-testid={`kds-cancel-${o.id}`}>إلغاء</Button>
                          )}
                        </div>
                      </CardContent>
                    </Card>
                  );
                })}
              </div>
            );
          })}
        </div>
      )}
      {/* p338: تذكرة الطبع التلقائي — مخفية على الشاشة، تظهر عند الطبع فقط */}
      {ticket && (
        <div id="kds-ticket" className="hidden print:block" dir="rtl" data-testid="kds-ticket">
          <style>{`@media print { body * { visibility: hidden; } #kds-ticket, #kds-ticket * { visibility: visible; } #kds-ticket { position: absolute; inset: 0; background: #fff; color: #000; padding: 24px; font-family: monospace; } }`}</style>
          <div style={{ textAlign: 'center', borderBottom: '2px dashed #000', paddingBottom: 8, marginBottom: 8 }}>
            <div style={{ fontSize: 22, fontWeight: 900 }}>طلب {ticket.code}</div>
            <div style={{ fontSize: 16 }}>الطاولة: {ticket.table_name || '—'} · المصدر: {(SRC[ticket.source] || SRC.pos).label}{ticket.created_by && ticket.created_by !== 'QR' ? ` · ${ticket.created_by}` : ''}</div>
            <div style={{ fontSize: 14 }}>{new Date(ticket.created_at).toLocaleString('ar-DZ')}</div>
          </div>
          <ul style={{ fontSize: 18, lineHeight: 1.9, listStyle: 'none', padding: 0 }}>
            {(ticket.items || []).map((it, i) => (
              <li key={i} style={{ borderBottom: '1px solid #ccc', padding: '4px 0' }}>
                <b>×{it.quantity}</b> {kn(it)}
                {(it.modifiers || []).map((m, j) => (<div key={j} style={{ fontSize: 15 }}>+ {km(m)}{m.price_delta ? ` (+${m.price_delta})` : ''}</div>))}
                {(it.removed_ingredients || []).length > 0 && (<div style={{ fontSize: 16, fontWeight: 900 }}>🚫 بدون: {(it.removed_ingredients || []).map((r) => kr(r)).join(" · ")}</div>)}{/* p621 */}
                {it.note && <div style={{ fontSize: 15, fontWeight: 700 }}>ملاحظة: {it.note}</div>}
              </li>
            ))}
          </ul>
          {ticket.notes && <div style={{ border: '2px solid #000', padding: 8, marginTop: 8, fontWeight: 700 }}>ملاحظات الطلب: {ticket.notes}</div>}
          <div style={{ textAlign: 'center', marginTop: 10, fontSize: 16 }}>الإجمالي: {ticket.total ?? 0} دج</div>
        </div>
      )}
    </div>
  );
}
