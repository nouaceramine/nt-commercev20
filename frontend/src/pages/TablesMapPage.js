// p310: خريطة الطاولات البصرية — حالة حية لكل طاولة مع طلبها النشط
import { useState, useEffect, useCallback, useRef } from 'react';
import apiClient from '../lib/apiClient';
import { errText } from '../lib/errorText';
import { useLanguage } from '../contexts/LanguageContext';
import { Layout } from '../components/Layout';
import { Card, CardContent } from '../components/ui/card';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Badge } from '../components/ui/badge';
import {
  Dialog, DialogContent, DialogHeader, DialogTitle,
} from '../components/ui/dialog';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../components/ui/select';  // p336
import { UtensilsCrossed, Plus, Trash2, Clock, RefreshCw, QrCode, Copy, Share2, Banknote, CalendarClock, Percent, Scissors, Printer, Download, Volume2, VolumeX } from 'lucide-react';  // p334+p336+p337+p366+p372+p377+p378
import { QRCodeCanvas } from 'qrcode.react';
import { useAuth } from '../contexts/AuthContext';
import { toast } from 'sonner';
import { startRealtime, onEvent, stopRealtime } from '../lib/realtime';

// p334: حقول روابط التواصل الاجتماعي
const SOCIAL_FIELDS = [
  { key: 'instagram', labelAr: 'رابط إنستغرام https://…', labelFr: 'Instagram https://…' },
  { key: 'facebook', labelAr: 'رابط فيسبوك https://…', labelFr: 'Facebook https://…' },
  { key: 'tiktok', labelAr: 'رابط تيك توك https://…', labelFr: 'TikTok https://…' },
  { key: 'google_maps', labelAr: 'رابط التقييم على خرائط جوجل https://…', labelFr: 'Google Maps https://…' },
  { key: 'whatsapp', labelAr: 'رابط واتساب https://wa.me/…', labelFr: 'WhatsApp https://wa.me/…' },
  { key: 'website', labelAr: 'موقعك الإلكتروني https://…', labelFr: 'Site web https://…' },
];

const elapsedMin = (iso) => {
  if (!iso) return 0;
  return Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 60000));
};

export default function TablesMapPage() {
  const { language } = useLanguage();
  const isAr = language === 'ar';
  const { user } = useAuth();
  const [tables, setTables] = useState([]);
  const [orders, setOrders] = useState([]);
  const [loading, setLoading] = useState(true);
  const [selTable, setSelTable] = useState(null);
  const [tName, setTName] = useState('');
  const [tSeats, setTSeats] = useState('4');
  const [tZone, setTZone] = useState('');
  const [, setTick] = useState(0);
  const [social, setSocial] = useState({ instagram: '', facebook: '', tiktok: '', google_maps: '', whatsapp: '', website: '' });  // p334
  const [savingSocial, setSavingSocial] = useState(false);  // p334
  const [payMode, setPayMode] = useState('postpaid');  // p336
  const [autoServe, setAutoServe] = useState('0');  // p643: جاهزية تلقائية بعد N دقيقة من طبع الوصل (0 = يدوي) — للمطبخ بلا شاشة
  const [kiosk, setKiosk] = useState({ enabled: false, counter_name: 'كشك', require_phone: false });  // p360
  const [savingKiosk, setSavingKiosk] = useState(false);  // p360
  // p337: خصومات + طلبيات مجدولة
  const [schedList, setSchedList] = useState([]);
  const [schedDlg, setSchedDlg] = useState(false);
  const [schedWhen, setSchedWhen] = useState('');
  const [schedRemind, setSchedRemind] = useState('1');
  const [schedPhone, setSchedPhone] = useState('');
  const [schedNotes, setSchedNotes] = useState('');
  const [schedItems, setSchedItems] = useState([]);
  const [schedEditId, setSchedEditId] = useState(null);  // p428: تعديل طلبية مجدولة قائمة
  const [products, setProducts] = useState([]);
  const [prodSearch, setProdSearch] = useState('');
  const [discType, setDiscType] = useState('percent');
  const [discValue, setDiscValue] = useState('');
  const [discCode, setDiscCode] = useState('');

  const fetchAll = useCallback(async () => {
    try {
      const [t, o, sc, rv] = await Promise.all([
        apiClient.get('/restaurant/tables'),
        apiClient.get('/restaurant/kitchen-orders?all=1'),  // p336: نرى طلبات «بانتظار الدفع» أيضًا
        apiClient.get('/restaurant/scheduled-orders').catch(() => ({ data: [] })),  // p337
        apiClient.get('/restaurant/reservations').catch(() => ({ data: [] })),  // p370
      ]);
      setTables(t.data || []);
      setOrders((o.data || []).filter(x => x.status !== 'served' && x.status !== 'cancelled'));
      setSchedList(sc.data || []);  // p337
      setResvList(rv.data || []);  // p370
    } catch (_e) { /* جلب دوري صامت */ }
    finally { setLoading(false); }
  }, []);

  useEffect(() => {
    fetchAll();
    startRealtime();
    const un1 = onEvent('kitchen_order.created', fetchAll);
    const un2 = onEvent('kitchen_order.updated', fetchAll);
    const un3 = onEvent('reservation.created', fetchAll);   // p393: تحديث فوري عند حجز جديد
    const un4 = onEvent('reservation.updated', fetchAll);   // p393: وعند تغيير حالة حجز
    const un5 = onEvent('scheduled_order.reminder', fetchAll); // p410: تحديث فوري عند تذكير طلبية مجدولة
    const poll = setInterval(fetchAll, 15000);
    const tick = setInterval(() => setTick(x => x + 1), 30000);
    return () => { un1 && un1(); un2 && un2(); un3 && un3(); un4 && un4(); un5 && un5(); clearInterval(poll); clearInterval(tick); stopRealtime(); };
  }, [fetchAll]);

  // p334: تحميل/حفظ روابط التواصل
  useEffect(() => {
    apiClient.get('/restaurant/settings/social').then(r => setSocial(prev => ({ ...prev, ...(r.data || {}) }))).catch(() => {});
    apiClient.get('/restaurant/settings/orders').then(r => { setPayMode(r.data?.payment_mode || 'postpaid'); setAutoServe(String(r.data?.auto_serve_minutes || 0)); }).catch(() => {});  // p336+p643
    apiClient.get('/restaurant/settings/kiosk').then(r => setKiosk(prev => ({ ...prev, ...(r.data || {}) }))).catch(() => {});  // p360
  }, []);

  // p367: دوران الطاولات — يُجلب عند الفتح وعند تغيير الفترة فقط (لا يدخل الجلب الدوري)
  const [tstats, setTstats] = useState(null);
  const [tstatsDays, setTstatsDays] = useState(7);
  const [wstats, setWstats] = useState(null);  // p369
  useEffect(() => {
    apiClient.get(`/restaurant/table-stats?days=${tstatsDays}`).then(r => setTstats(r.data)).catch(() => {});
    apiClient.get(`/restaurant/waiter-stats?days=${tstatsDays}`).then(r => setWstats(r.data)).catch(() => {});  // p369
  }, [tstatsDays]);

  // p371: تقرير إقفال اليوم (Z) — يُجلب عند تغيير التاريخ فقط
  const [zrep, setZrep] = useState(null);
  const [zdate, setZdate] = useState('');
  useEffect(() => {
    apiClient.get(`/restaurant/z-report${zdate ? `?date=${zdate}` : ''}`).then(r => setZrep(r.data)).catch(() => {});
  }, [zdate]);

  // p380: تقرير فترة مخصصة — يُجلب عند الضغط على «عرض» فقط
  const [period, setPeriod] = useState(null);
  const [pFrom, setPFrom] = useState('');
  const [pTo, setPTo] = useState('');
  const [pLoading, setPLoading] = useState(false);
  const [pCompare, setPCompare] = useState(false);  // p389: مقارنة بالفترة السابقة
  const loadPeriod = async (cmp) => {
    setPLoading(true);
    try {
      const useCmp = typeof cmp === 'boolean' ? cmp : pCompare;
      let q = `${pFrom ? `date_from=${pFrom}&` : ''}${pTo ? `date_to=${pTo}` : ''}`;
      if (useCmp) q += `${q ? '&' : ''}compare=1`;
      const res = await apiClient.get(`/restaurant/period-report${q ? `?${q}` : ''}`);
      setPeriod(res.data);
    } catch (e) { toast.error(errText(e)); }
    finally { setPLoading(false); }
  };
  const downloadPeriodPdf = async () => {
    try {
      const q = `${pFrom ? `date_from=${pFrom}&` : ''}${pTo ? `date_to=${pTo}` : ''}`;
      const res = await apiClient.get(`/restaurant/period-report.pdf${q ? `?${q}` : ''}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url; a.download = `period-report.pdf`;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل PDF' : 'Echec PDF'); }
  };
  // p394: تصدير التقرير المخصص CSV (BOM عربي لـ Excel)
  const downloadPeriodCsv = async () => {
    try {
      const _pp = [];
      if (pFrom) _pp.push(`date_from=${pFrom}`);
      if (pTo) _pp.push(`date_to=${pTo}`);
      if (pCompare) _pp.push('compare=1');  // p414: تضمين قسم المقارنة عند تفعيل التبديل
      const q = _pp.join('&');
      const res = await apiClient.get(`/restaurant/period-report.csv${q ? `?${q}` : ''}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url; a.download = `period-report.csv`;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };

  // p379: تنزيل تقرير الإقفال Z كملف PDF — جلب مصادق عليه ثم تنزيل
  const downloadZPdf = async () => {
    try {
      const res = await apiClient.get(`/restaurant/z-report.pdf${zdate ? `?date=${zdate}` : ''}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `z-report-${zdate || 'today'}.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل PDF' : 'Echec PDF'); }
  };
  // p401: تصدير الإقفال اليومي Z كملف CSV (BOM عربي لـ Excel)
  const downloadZCsv = async () => {
    try {
      const res = await apiClient.get(`/restaurant/z-report.csv${zdate ? `?date=${zdate}` : ''}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `z-report-${zdate || 'today'}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };
  // p385: تحميل تقرير أداء الندل PDF (نفس فترة جدول الأداء tstatsDays)
  const downloadWsPdf = async () => {
    try {
      const res = await apiClient.get(`/restaurant/waiter-stats.pdf?days=${tstatsDays}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `waiter-stats-${tstatsDays}d.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل PDF' : 'Echec PDF'); }
  };
  // p397: تصدير أداء الندل CSV (BOM عربي لـ Excel — نفس فترة الجدول)
  const downloadWsCsv = async () => {
    try {
      const res = await apiClient.get(`/restaurant/waiter-stats.csv?days=${tstatsDays}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `waiter-stats-${tstatsDays}d.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };
  // p388: تحميل تقرير الحجوزات PDF (الفترة الافتراضية: آخر 7 أيام — حدود الباك-إند)
  const downloadResvPdf = async () => {
    try {
      const res = await apiClient.get('/restaurant/reservations/report.pdf', { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'reservations-report.pdf';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل PDF' : 'Echec PDF'); }
  };
  // p465: اتجاه التغيّب عن الحجوزات CSV (BOM عربي لـ Excel — 30 يومًا)
  const downloadNoshowCsv = async () => {
    try {
      const res = await apiClient.get('/restaurant/no-show-rate.csv?days=30', { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'no-show-rate-30d.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };
  // p406: تصدير تقرير الحجوزات CSV (BOM عربي لـ Excel — نفس فترة تقرير PDF)
  const downloadResvCsv = async () => {
    try {
      const res = await apiClient.get('/restaurant/reservations/report.csv', { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'reservations-report.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };
  // p392: تحميل تقرير دوران الطاولات PDF (نفس فترة الجدول tstatsDays)
  const downloadTablePdf = async () => {
    try {
      const res = await apiClient.get(`/restaurant/table-stats.pdf?days=${tstatsDays}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `table-stats-${tstatsDays}d.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل PDF' : 'Echec PDF'); }
  };
  // p404: تصدير دوران الطاولات CSV (BOM عربي لـ Excel — نفس فترة الجدول)
  const downloadTableCsv = async () => {
    try {
      const res = await apiClient.get(`/restaurant/table-stats.csv?days=${tstatsDays}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `table-stats-${tstatsDays}d.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };
  // p418: منحنى الإيرادات PDF (نفس فترة trendDays)
  const downloadTrendPdf = async () => {
    try {
      const res = await apiClient.get(`/restaurant/revenue-trend.pdf?days=${trendDays}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `revenue-trend-${trendDays}d.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل PDF' : 'Echec PDF'); }
  };
  // p417: تصدير الطلبيات المجدولة CSV (BOM عربي لـ Excel)
  const downloadSchedCsv = async () => {
    try {
      const res = await apiClient.get('/restaurant/scheduled-orders.csv', { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'scheduled-orders.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };
  // p461: الطاولات الخاملة CSV (BOM عربي لـ Excel — نفس فترة trendDays)
  const downloadIdleCsv = async () => {
    try {
      const res = await apiClient.get(`/restaurant/idle-tables.csv?days=${trendDays}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `idle-tables-${trendDays}d.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };
  // p448: أداء الطاولات CSV (BOM عربي لـ Excel — نفس فترة trendDays)
  const downloadTablesPerfCsv = async () => {
    try {
      const res = await apiClient.get(`/restaurant/tables-performance.csv?days=${trendDays}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `tables-performance-${trendDays}d.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };
  // p444: المبيعات حسب يوم الأسبوع CSV (BOM عربي لـ Excel — نفس فترة trendDays)
  const downloadWdaysCsv = async () => {
    try {
      const res = await apiClient.get(`/restaurant/sales-by-weekday.csv?days=${trendDays}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `sales-by-weekday-${trendDays}d.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };

  // p450: توزيع طرق الدفع CSV (BOM عربي لـ Excel — نفس فترة trendDays)
  const downloadPaymCsv = async () => {
    try {
      const res = await apiClient.get(`/restaurant/payment-methods.csv?days=${trendDays}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `payment-methods-${trendDays}d.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };
  // p453: تقرير الخصومات PDF (نفس فترة trendDays)
  const downloadDiscPdf = async () => {
    try {
      const res = await apiClient.get(`/restaurant/discounts.pdf?days=${trendDays}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `discounts-${trendDays}d.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل PDF' : 'Echec PDF'); }
  };
  // p441: تقرير الخصومات CSV (BOM عربي لـ Excel — نفس فترة trendDays)
  const downloadDiscCsv = async () => {
    try {
      const res = await apiClient.get(`/restaurant/discounts.csv?days=${trendDays}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `discounts-${trendDays}d.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };

  // p437: المبيعات حسب الساعة CSV (BOM عربي لـ Excel — نفس فترة trendDays)
  const downloadHoursCsv = async () => {
    try {
      const res = await apiClient.get(`/restaurant/sales-by-hour.csv?days=${trendDays}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `sales-by-hour-${trendDays}d.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };

  // p462: متوسط قيمة الطلب اليومي CSV (BOM عربي لـ Excel — نفس فترة trendDays أو مرشّح p472)
  const downloadAovCsv = async () => {
    try {
      const rng = (repFrom || repTo) ? `&date_from=${repFrom}&date_to=${repTo}` : '';
      const res = await apiClient.get(`/restaurant/aov-trend.csv?days=${trendDays}${rng}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `aov-trend-${trendDays}d.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };
  // p408: تصدير منحنى الإيرادات CSV (BOM عربي لـ Excel — نفس فترة المنحنى trendDays)
  const downloadTrendCsv = async () => {
    try {
      const rng = (repFrom || repTo) ? `&date_from=${repFrom}&date_to=${repTo}` : '';
      const res = await apiClient.get(`/restaurant/revenue-trend.csv?days=${trendDays}${rng}`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `revenue-trend-${trendDays}d.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل CSV' : 'Echec CSV'); }
  };

  // p378: تنبيه النادل عند جاهزية الطلب — حدث SSE مع صوت اختياري (WebAudio بلا ملفات)
  const beep = useCallback(() => {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.connect(gain); gain.connect(ctx.destination);
      osc.frequency.value = 880; osc.type = 'sine';
      gain.gain.setValueAtTime(0.15, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.6);
      osc.start(); osc.stop(ctx.currentTime + 0.6);
      osc.onended = () => { try { ctx.close(); } catch (_e) {} };
    } catch (_e) { /* الصوت غير متاح في هذا المتصفح */ }
  }, []);

  useEffect(() => {
    const un = onEvent('kitchen_order.updated', (payload) => {
      if (payload && payload.status === 'served') {
        toast.success(
          isAr
            ? `✅ الطلب ${payload.code || ''} جاهز${payload.table_name ? ' — الطاولة ' + payload.table_name : ''}`
            : `✅ Commande ${payload.code || ''} prete${payload.table_name ? ' — ' + payload.table_name : ''}`,
          { duration: 8000 }
        );
        if (localStorage.getItem('waiter_sound') !== '0') beep();
      }
    });
    return () => { un && un(); };
  }, [isAr, beep]);

  // p393: منبثق فوري عند وصول حجز جديد عبر SSE
  useEffect(() => {
    const un = onEvent('reservation.created', (payload) => {
      if (payload) {
        toast.success(
          isAr
            ? `📅 حجز جديد — ${payload.customer_name || ''}${payload.table_name ? ' — ' + payload.table_name : ''}`
            : `📅 Reservation — ${payload.customer_name || ''}${payload.table_name ? ' — ' + payload.table_name : ''}`,
          { duration: 7000 }
        );
      }
    });
    return () => { un && un(); };
  }, [isAr]);

  // p410: منبثق فوري عند تذكير طلبية مجدولة عبر SSE (تُرسل مرة واحدة لكل طلبية — reminder_sent)
  useEffect(() => {
    const un = onEvent('scheduled_order.reminder', (payload) => {
      if (payload) {
        toast.info(
          isAr
            ? `🗓 تذكير — الطلبية ${payload.code || ''} تقترب${payload.table_name ? ' — ' + payload.table_name : ''} — جهّزوا المكونات`
            : `🗓 Rappel — commande ${payload.code || ''} bientot${payload.table_name ? ' — ' + payload.table_name : ''}`,
          { duration: 9000 }
        );
        console.info('sched-reminder-toast', payload.order_id || '');
      }
    });
    return () => { un && un(); };
  }, [isAr]);

  // p370: حجوزات الطاولات المسبقة (نُقل التصريح فوق effect الـp398 — كان resvList في TDZ يُسقط الصفحة كلها)
  const [resvList, setResvList] = useState([]);

  // p398: تنبيه صوتي + منبثق عند دخول حجز نافذة الـ30 دقيقة — مرة واحدة لكل حجز
  const resvAlerted = useRef(new Set());
  useEffect(() => {
    const ids = new Set();
    const fresh = [];
    (resvList || []).forEach((r) => {
      if (r.status !== 'booked') return;
      const ms = new Date(r.reserved_for) - Date.now();
      if (ms > 0 && ms <= 30 * 60000) {
        ids.add(r.id);
        if (!resvAlerted.current.has(r.id)) fresh.push(r);
      }
    });
    resvAlerted.current.forEach((id) => { if (!ids.has(id)) resvAlerted.current.delete(id); });
    if (!fresh.length) return;
    fresh.forEach((r) => resvAlerted.current.add(r.id));
    toast.warning(
      isAr
        ? `⏰ حجز يحين خلال 30 دقيقة — ${fresh[0].customer_name || ''}${fresh[0].table_name ? ' — ' + fresh[0].table_name : ''}${fresh.length > 1 ? ` (+${fresh.length - 1})` : ''}`
        : `⏰ Reservation dans 30min — ${fresh[0].customer_name || ''}${fresh.length > 1 ? ` (+${fresh.length - 1})` : ''}`,
      { duration: 9000 }
    );
    if (localStorage.getItem('waiter_sound') !== '0') beep();
    console.info('resv-soon-alert', fresh.map((r) => r.id).join(','));
  }, [resvList, isAr, beep]);

  // p374: منحنى الإيرادات متعدد الأيام — يُجلب عند تغيير الفترة فقط
  const [trend, setTrend] = useState(null);
  const [trendDays, setTrendDays] = useState(7);
  // p472: مرشّحات من/إلى موحّدة للتقارير (عند تركهما فارغين يُعتمد trendDays كما كان)
  const [repFrom, setRepFrom] = useState('');
  const [repTo, setRepTo] = useState('');
  useEffect(() => {
    apiClient.get(`/restaurant/revenue-trend?days=${trendDays}`).then(r => setTrend(r.data)).catch(() => {});
  }, [trendDays]);

  const [resvDlg, setResvDlg] = useState(false);
  const [resvTable, setResvTable] = useState('');
  const [resvName, setResvName] = useState('');
  const [resvPhone, setResvPhone] = useState('');
  const [resvWhen, setResvWhen] = useState('');
  const [resvSize, setResvSize] = useState('2');
  const [resvSaving, setResvSaving] = useState(false);
  const [resvEditId, setResvEditId] = useState(null);  // p429: تعديل حجز قائم
  const saveResv = async () => {
    setResvSaving(true);
    try {
      if (resvEditId) {
        // p429: تعديل حجز قائم
        await apiClient.put(`/restaurant/reservations/${resvEditId}`, {
          table_id: resvTable, customer_name: resvName.trim(),
          customer_phone: resvPhone.trim() || null, reserved_for: resvWhen,
          party_size: Number(resvSize) || 1,
        });
        toast.success(isAr ? 'عُدّل الحجز' : 'Modifiee');
      } else {
        await apiClient.post('/restaurant/reservations', {
          table_id: resvTable, customer_name: resvName.trim(),
          customer_phone: resvPhone.trim() || null, reserved_for: resvWhen,
          party_size: Number(resvSize) || 1,
        });
        toast.success(isAr ? 'سُجّل الحجز' : 'Reservation enregistree');
      }
      setResvDlg(false); setResvName(''); setResvPhone(''); setResvWhen(''); setResvEditId(null);
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setResvSaving(false); }
  };
  // p429: فتح حوار الحجز معبأً للتعديل
  const openResvEdit = (r) => {
    setResvEditId(r.id);
    setResvTable(r.table_id || '');
    setResvName(r.customer_name || '');
    setResvPhone(r.customer_phone || '');
    try { setResvWhen(r.reserved_for ? new Date(r.reserved_for).toISOString().slice(0, 16) : ''); } catch (_e) { setResvWhen(''); }
    setResvSize(String(r.party_size || 2));
    setResvDlg(true);
  };
  const resvStatus = async (id, status) => {
    try {
      await apiClient.put(`/restaurant/reservations/${id}/status`, { status });
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };
  // p433: حذف الحجز نهائيًا (الملغى / لم يحضر فقط — الخادم يرفض القائم)
  const deleteResv = async (r) => {
    if (!window.confirm(isAr ? `حذف حجز «${r.customer_name}» نهائيًا؟` : `Supprimer definitivement ?`)) return;
    try {
      await apiClient.delete(`/restaurant/reservations/${r.id}`);
      toast.success(isAr ? 'حُذف الحجز' : 'Supprime');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };

  const saveSocial = async () => {
    setSavingSocial(true);
    try {
      await apiClient.put('/restaurant/settings/social', social);
      toast.success(isAr ? 'حُفظت الروابط — ستظهر للزبائن في صفحة الطلب' : 'Liens enregistres');
    } catch (e) { toast.error(errText(e)); }
    finally { setSavingSocial(false); }
  };

  // p336: حفظ نمط الدفع
  const savePayMode = async (v) => {
    try {
      await apiClient.put('/restaurant/settings/orders', { payment_mode: v });
      setPayMode(v);
      toast.success(isAr
        ? (v === 'prepaid' ? 'الدفع المسبق مفعّل — الطلبات الجديدة لا تدخل المطبخ إلا بعد تأكيد الدفع' : 'الدفع بعد التسليم — الطلبات تدخل المطبخ فورًا')
        : 'Mode enregistre');
    } catch (e) { toast.error(errText(e)); }
  };

  // p643: جاهزية تلقائية — الطلب «قيد التحضير» يصبح «جاهز» بعد N دقيقة من طبع وصل المطبخ
  // يغني عن شاشة المطبخ إلى حين اقتناء حاسوب (PUT يتطلب payment_mode دائمًا)
  const saveAutoServe = async (v) => {
    const n = Math.max(0, Math.min(720, parseInt(v, 10) || 0));
    try {
      await apiClient.put('/restaurant/settings/orders', { payment_mode: payMode, auto_serve_minutes: n });
      setAutoServe(String(n));
      toast.success(isAr
        ? (n > 0 ? `الطلب يصبح «جاهز» تلقائيًا بعد ${n} دقيقة من الطبع` : 'الجاهزية التلقائية موقوفة — وسم «جاهز» يدوي')
        : 'Enregistre');
    } catch (e) { toast.error(errText(e)); }
  };

  // p360: حفظ إعدادات الكشك الذاتي
  const saveKiosk = async (patch) => {
    const next = { ...kiosk, ...patch };
    setKiosk(next);
    setSavingKiosk(true);
    try {
      await apiClient.put('/restaurant/settings/kiosk', next);
      toast.success(isAr ? (next.enabled ? 'الكشك مفعّل — افتح الرابط على شاشة المحل' : 'الكشك موقوف') : 'Kiosque enregistre');
    } catch (e) { toast.error(errText(e)); }
    finally { setSavingKiosk(false); }
  };

  // p366: تقسيم الفاتورة — دفع عناصر محددة في دفعة مستقلة
  const [splitOpen, setSplitOpen] = useState(false);
  const [moveTarget, setMoveTarget] = useState('');  // p396: وجهة نقل الطلب
  const [splitSel, setSplitSel] = useState([]);
  const [receipt, setReceipt] = useState(null);  // p372: فاتورة الزبون للطباعة
  const [printMode, setPrintMode] = useState(null);  // p375: receipt | z | qrsheet — أي منطقة طباعة تظهر  (p643: qrsheet)
  const [soundOn, setSoundOn] = useState(() => localStorage.getItem('waiter_sound') !== '0');  // p378
  const [splitMethod, setSplitMethod] = useState('cash');
  // p396: نقل الطلب النشط إلى طاولة أخرى — يحرّر الحالية ويشغل الهدف
  const moveOrder = async (ord) => {
    if (!ord || !moveTarget) return;
    try {
      await apiClient.put(`/restaurant/kitchen-orders/${ord.id}/table`, { table_id: moveTarget });
      toast.success(isAr ? 'نُقل الطلب إلى الطاولة الجديدة' : 'Commande deplacee');
      setMoveTarget('');
      setSelTable(null);
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };
  const [splitPaying, setSplitPaying] = useState(false);
  const toggleSplitItem = (i) => setSplitSel(s => s.includes(i) ? s.filter(x => x !== i) : [...s, i]);
  const paySplit = async (ord) => {
    if (!splitSel.length) return;
    setSplitPaying(true);
    try {
      await apiClient.post(`/restaurant/kitchen-orders/${ord.id}/pay`, { method: splitMethod, item_indexes: splitSel });
      toast.success(isAr ? 'سُجّلت الدفعة' : 'Versement enregistre');
      setSplitSel([]); setSplitOpen(false);
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setSplitPaying(false); }
  };

  // p372: فاتورة الزبون — جلب البيانات من الخادم ثم طباعة منطقة مخفية
  const printReceipt = async (oid) => {
    try {
      const res = await apiClient.get(`/restaurant/kitchen-orders/${oid}/receipt`);
      setPrintMode('receipt');
      setReceipt(res.data);
      setTimeout(() => { try { window.print(); } catch (_e) {} }, 400);
    } catch (_e) { toast.error(isAr ? 'تعذر جلب الفاتورة' : 'Recu indisponible'); }
  };

  // p377: تحميل فاتورة الزبون PDF — جلب مصادق عليه ثم تنزيل كملف
  const downloadReceiptPdf = async (oid, code) => {
    try {
      const res = await apiClient.get(`/restaurant/kitchen-orders/${oid}/receipt.pdf`, { responseType: 'blob' });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `receipt-${code || oid}.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (_e) { toast.error(isAr ? 'تعذر تحميل PDF' : 'Echec PDF'); }
  };

  // p336: تأكيد دفع طلب (كاش) من خريطة الطاولات
  const payOrder = async (oid) => {
    try {
      await apiClient.post(`/restaurant/kitchen-orders/${oid}/pay`, { method: 'cash' });
      toast.success(isAr ? 'أُكّد الدفع — الطلب في المطبخ الآن' : 'Paiement confirme');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };

  // p337: خصم على الطلب النشط — نسبة/مبلغ مباشر أو كوبون
  const applyDiscount = async (oid) => {
    try {
      const body = discCode.trim()
        ? { code: discCode.trim() }
        : { type: discType, value: Number(discValue) };
      await apiClient.post(`/restaurant/kitchen-orders/${oid}/discount`, body);
      toast.success(isAr ? 'طُبّق الخصم' : 'Remise appliquee');
      setDiscCode(''); setDiscValue('');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };
  const removeDiscount = async (oid) => {
    try {
      await apiClient.delete(`/restaurant/kitchen-orders/${oid}/discount`);
      toast.success(isAr ? 'أُزيل الخصم' : 'Remise retiree');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };

  // p337: الطلبيات المجدولة — إرسال للمطبخ + تسجيل طلبية جديدة
  const activateSched = async (oid) => {
    try {
      await apiClient.post(`/restaurant/scheduled-orders/${oid}/activate`);
      toast.success(isAr ? 'دخلت المطبخ الآن' : 'Envoyee en cuisine');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };
  // p424/p425: إلغاء الطلبية المجدولة + تأجيلها يومًا
  const cancelSched = async (oid) => {
    try {
      await apiClient.delete(`/restaurant/scheduled-orders/${oid}`);
      toast.success(isAr ? 'أُلغيت الطلبية' : 'Annulee');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };
  const postponeSched = async (oid) => {
    try {
      await apiClient.post(`/restaurant/scheduled-orders/${oid}/postpone`, { days: 1 });
      toast.success(isAr ? 'أُجّلت يومًا كاملًا' : 'Reportee +1j');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };
  // p428: فتح حوار الجدولة معبأً للتعديل
  const openSchedEdit = (o) => {
    setSchedEditId(o.id);
    setSchedItems((o.items || []).map(i => ({ product_id: i.product_id || null, product_name: i.product_name,
      quantity: i.quantity || 1, unit_price: i.unit_price || 0, note: i.note || '' })));
    try { setSchedWhen(o.scheduled_for ? new Date(o.scheduled_for).toISOString().slice(0, 16) : ''); } catch (_e) { setSchedWhen(''); }
    setSchedRemind(String(o.remind_days || 1));
    setSchedPhone(o.customer_phone || '');
    setSchedNotes(o.notes || '');
    setSchedDlg(true); loadProducts();
  };
  const loadProducts = async () => {
    if (products.length) return;
    try {
      const { data } = await apiClient.get('/products?limit=1000');
      setProducts((data?.items || data || []).filter(p => Number(p.retail_price) > 0 && p.is_active !== false));
    } catch (_e) { /* صامت */ }
  };
  const addSchedItem = (p) => {
    setSchedItems(prev => {
      const ex = prev.find(x => x.product_id === p.id);
      if (ex) return prev.map(x => x.product_id === p.id ? { ...x, quantity: x.quantity + 1 } : x);
      return [...prev, { product_id: p.id, product_name: p.name_ar || p.name, quantity: 1, unit_price: Number(p.retail_price) || 0 }];
    });
  };
  const submitSched = async () => {
    if (!schedWhen) { toast.error(isAr ? 'حدد موعد التجهيز' : 'Date requise'); return; }
    if (!schedItems.length) { toast.error(isAr ? 'أضف صنفًا واحدًا على الأقل' : 'Ajoutez un article'); return; }
    try {
      if (schedEditId) {
        // p428: تعديل طلبية قائمة
        await apiClient.put(`/restaurant/scheduled-orders/${schedEditId}`, {
          items: schedItems,
          scheduled_for: new Date(schedWhen).toISOString(),
          remind_days: Number(schedRemind),
          customer_phone: schedPhone.trim() || null,
          notes: schedNotes.trim() || null,
        });
        toast.success(isAr ? 'عُدّلت الطلبية' : 'Modifiee');
      } else {
        await apiClient.post('/restaurant/kitchen-orders', {
          items: schedItems,
          scheduled_for: new Date(schedWhen).toISOString(),
          remind_days: Number(schedRemind),
          customer_phone: schedPhone.trim() || null,
          notes: schedNotes.trim() || null,
          source: 'pos',
        });
        toast.success(isAr ? 'سُجّلت الطلبية المجدولة' : 'Commande planifiee');
      }
      setSchedDlg(false); setSchedItems([]); setSchedWhen(''); setSchedPhone(''); setSchedNotes(''); setSchedEditId(null);
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };

  const addTable = async () => {
    if (!tName.trim()) { toast.error(isAr ? 'اسم الطاولة مطلوب' : 'Nom requis'); return; }
    try {
      await apiClient.post('/restaurant/tables', { name: tName.trim(), seats: parseInt(tSeats) || 4, zone: tZone.trim() || null });
      toast.success(isAr ? 'أُضيفت الطاولة' : 'Table ajoutee');
      setTName(''); setTSeats('4'); setTZone('');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };

  const deleteTable = async (t) => {
    try {
      await apiClient.delete(`/restaurant/tables/${t.id}`);
      toast.success(isAr ? 'حُذفت الطاولة' : 'Table supprimee');
      setSelTable(null);
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };

  const checkout = async (t) => {
    try {
      await apiClient.post(`/restaurant/tables/${t.id}/checkout`, {});
      toast.success(isAr ? 'حُرّرت الطاولة' : 'Table liberee');
      setSelTable(null);
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };

  const activeOrder = (t) => orders.find(o => o.id === t.active_order_id);
  const zones = [...new Set(tables.map(t => t.zone).filter(Boolean))];
  const zoneOf = (z) => tables.filter(t => (t.zone || '') === z);
  const groups = zones.length ? [...zones.map(z => ({ z, list: zoneOf(z) })), { z: '', list: zoneOf('') }].filter(g => g.list.length)
    : [{ z: '', list: tables }];

  return (
    <Layout>
      <div className="p-4 space-y-4" dir="rtl" data-testid="tables-map-page">
        <div className="flex items-center justify-between flex-wrap gap-2">
          <h1 className="text-2xl font-bold flex items-center gap-2">
            <UtensilsCrossed className="h-7 w-7" /> {isAr ? 'خريطة الطاولات' : 'Plan des tables'}
          </h1>
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" data-testid="waiter-sound-toggle"
              title={isAr ? 'تنبيه صوتي عند جاهزية الطلب' : 'Alerte sonore'}
              onClick={() => { const v = !soundOn; setSoundOn(v); localStorage.setItem('waiter_sound', v ? '1' : '0'); toast.success(v ? (isAr ? 'التنبيه الصوتي مفعّل' : 'Son active') : (isAr ? 'التنبيه الصوتي متوقف' : 'Son coupe')); }}>
              {soundOn ? <Volume2 className="h-4 w-4" /> : <VolumeX className="h-4 w-4" />}
            </Button>
            <Button variant="outline" size="sm" data-testid="qr-sheet-print"
              title={isAr ? 'طباعة ورقة QR — المنيو العام + رمز كل طاولة' : 'Imprimer les QR'}
              onClick={() => { setPrintMode('qrsheet'); setTimeout(() => { try { window.print(); } catch (_e) {} }, 300); }}>
              <QrCode className="h-4 w-4 ml-1" />{isAr ? 'طباعة QR' : 'QR'}
            </Button>
            <Button variant="outline" size="sm" onClick={fetchAll} data-testid="tables-refresh">
              <RefreshCw className="h-4 w-4 ml-1" /> {isAr ? 'تحديث' : 'Rafraichir'}
            </Button>
          </div>
        </div>

        <Card>
          <CardContent className="p-3 flex flex-wrap gap-2 items-center">
            <Input value={tName} onChange={e => setTName(e.target.value)} placeholder={isAr ? 'اسم الطاولة (T1)' : 'Nom'} className="w-40" data-testid="table-add-name" />
            <Input value={tSeats} onChange={e => setTSeats(e.target.value)} type="number" min="1" className="w-20" dir="ltr" title={isAr ? 'المقاعد' : 'Places'} data-testid="table-add-seats" />
            <Input value={tZone} onChange={e => setTZone(e.target.value)} placeholder={isAr ? 'المنطقة (اختياري)' : 'Zone'} className="w-32" data-testid="table-add-zone" />
            <Button onClick={addTable} data-testid="table-add-btn"><Plus className="h-4 w-4 ml-1" />{isAr ? 'إضافة طاولة' : 'Ajouter'}</Button>
          </CardContent>
        </Card>

        {/* p334: روابط التواصل الاجتماعي — تظهر للزبون في صفحة QR مع زر مشاركة الطاولة */}
        <Card data-testid="social-links-card">
          <CardContent className="p-3 space-y-2">
            <h2 className="font-semibold text-sm flex items-center gap-2">
              <Share2 className="h-4 w-4" />{isAr ? 'روابط التواصل الاجتماعي (تظهر للزبون في صفحة الطلب)' : 'Reseaux sociaux'}
            </h2>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2">
              {SOCIAL_FIELDS.map(f => (
                <Input key={f.key} value={social[f.key]} onChange={e => setSocial(prev => ({ ...prev, [f.key]: e.target.value }))}
                  placeholder={isAr ? f.labelAr : f.labelFr} className="h-9 text-sm" dir="ltr" data-testid={`social-${f.key}`} />
              ))}
            </div>
            <div className="flex items-center gap-3 flex-wrap">
              <Button size="sm" onClick={saveSocial} disabled={savingSocial} data-testid="social-save">{isAr ? 'حفظ الروابط' : 'Enregistrer'}</Button>
              <p className="text-[11px] text-muted-foreground">
                {isAr ? 'عند حفظ أي رابط يظهر للزبون قسم «تابعنا وقيّمنا» + زر «شارك الطاولة مع أصدقائك» — طلبات الأصدقاء تجتمع تلقائيًا على نفس الطاولة' : ''}
              </p>
            </div>
          </CardContent>
        </Card>

        {/* p336: نمط الدفع — مسبق أو بعد التسليم */}
        <Card data-testid="order-settings-card">
          <CardContent className="p-3 flex flex-wrap items-center gap-3">
            <h2 className="font-semibold text-sm flex items-center gap-2">
              <Banknote className="h-4 w-4" />{isAr ? 'نمط الدفع للطلبات' : 'Mode de paiement'}
            </h2>
            <Select value={payMode} onValueChange={savePayMode}>
              <SelectTrigger className="w-full sm:w-96" data-testid="payment-mode-select"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="postpaid" data-testid="payment-mode-postpaid">{isAr ? 'الدفع بعد التسليم — الطلب يدخل المطبخ فورًا' : 'Paiement apres livraison'}</SelectItem>
                <SelectItem value="prepaid" data-testid="payment-mode-prepaid">{isAr ? 'الدفع مسبقًا — لا يدخل المطبخ إلا بعد تأكيد الدفع' : 'Paiement anticipe'}</SelectItem>
              </SelectContent>
            </Select>
            {/* p643: جاهزية تلقائية بلا شاشة مطبخ — الوصل المطبوع يكفي، وبعد N دقيقة يُوسم «جاهز» */}
            <div className="flex items-center gap-2 border-r pr-3 mr-1" data-testid="auto-serve-row">
              <label className="text-xs font-bold text-muted-foreground whitespace-nowrap" htmlFor="auto-serve-minutes">{isAr ? 'وسم «جاهز» تلقائيًا بعد' : 'Pret auto apres'}</label>
              <Input id="auto-serve-minutes" value={autoServe} onChange={e => setAutoServe(e.target.value)}
                onBlur={() => saveAutoServe(autoServe)} onKeyDown={e => { if (e.key === 'Enter') e.target.blur(); }}
                inputMode="numeric" dir="ltr" className="h-9 w-16 text-center font-bold" data-testid="auto-serve-minutes" />
              <span className="text-xs text-muted-foreground whitespace-nowrap">{isAr ? 'دقيقة من الطبع (0 = يدوي — للمطبخ بلا حاسوب)' : 'min (0 = manuel)'}</span>
            </div>
          </CardContent>
        </Card>

        {/* p360: الكشك الذاتي — الزبون يطلب من شاشة المحل */}
        <Card data-testid="kiosk-settings-card">
          <CardContent className="p-3 space-y-2">
            <div className="flex flex-wrap items-center gap-3">
              <h2 className="font-semibold text-sm flex items-center gap-2">
                <QrCode className="h-4 w-4" />{isAr ? 'الكشك الذاتي (الزبون يطلب من شاشة المحل)' : 'Kiosque libre-service'}
              </h2>
              <Button size="sm" variant={kiosk.enabled ? 'default' : 'outline'} disabled={savingKiosk}
                onClick={() => saveKiosk({ enabled: !kiosk.enabled })} data-testid="kiosk-toggle">
                {kiosk.enabled ? (isAr ? 'مفعّل — اضغط للإيقاف' : 'Actif') : (isAr ? 'موقوف — اضغط للتفعيل' : 'Inactif')}
              </Button>
              <Input value={kiosk.counter_name || ''} onChange={e => setKiosk(prev => ({ ...prev, counter_name: e.target.value }))}
                onBlur={() => saveKiosk({})} placeholder={isAr ? 'اسم الكشك (كشك 1…)' : 'Nom'} className="h-9 text-sm w-40" data-testid="kiosk-counter-name" />
              <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                <input type="checkbox" checked={!!kiosk.require_phone} onChange={e => saveKiosk({ require_phone: e.target.checked })} data-testid="kiosk-require-phone" />
                {isAr ? 'الهاتف إجباري' : 'Tel obligatoire'}
              </label>
            </div>
            {kiosk.enabled && (
              <div className="flex flex-wrap items-center gap-2 text-xs" data-testid="kiosk-link-row">
                <span className="text-muted-foreground">{isAr ? 'افتح هذا الرابط بملء الشاشة على جهاز الكونتوار:' : 'Lien:'}</span>
                <code className="bg-muted rounded px-2 py-1 break-all" dir="ltr" data-testid="kiosk-url">{`${window.location.origin}/kiosk/${user?.tenant_id}`}</code>
                <Button size="sm" variant="outline" className="h-7"
                  onClick={() => { try { navigator.clipboard.writeText(`${window.location.origin}/kiosk/${user?.tenant_id}`); toast.success(isAr ? 'نُسخ الرابط' : 'Lien copie'); } catch (_e) {} }}
                  data-testid="kiosk-copy">
                  <Copy className="h-3.5 w-3.5 ml-1" />{isAr ? 'نسخ' : 'Copier'}
                </Button>
                <a href={`/kiosk/${user?.tenant_id}`} target="_blank" rel="noopener noreferrer"
                  className="underline text-primary" data-testid="kiosk-open">{isAr ? 'فتح الكشك' : 'Ouvrir'}</a>
              </div>
            )}
            <p className="text-[11px] text-muted-foreground">
              {isAr ? 'طلبات الكشك تدخل شاشة المطبخ فورًا (أو بعد الدفع في النمط المسبق) باسم الكشك بدل الطاولة، ويظهر للزبون رقم طلب كبير' : ''}
            </p>
          </CardContent>
        </Card>

        {/* p367: دوران الطاولات — طلبات/إيراد/مدة الجلسة لكل طاولة */}
        <Card data-testid="table-stats">
          <CardContent className="p-3 space-y-2">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <h2 className="font-semibold text-sm flex items-center gap-2">
                <Clock className="h-4 w-4" />{isAr ? 'دوران الطاولات' : 'Rotation des tables'}
              </h2>
              <div className="flex items-center gap-1">
                <Button size="sm" variant="outline" className="h-8 px-2" data-testid="tstats-pdf-btn" onClick={downloadTablePdf}
                  title={isAr ? 'تقرير دوران الطاولات PDF' : 'Rotation PDF'}>
                  <Download className="h-3.5 w-3.5" />
                </Button>
                <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="tstats-csv-btn" onClick={downloadTableCsv}
                  title={isAr ? 'تصدير CSV (Excel)' : 'Exporter CSV'}>
                  CSV
                </Button>
                <Select value={String(tstatsDays)} onValueChange={v => setTstatsDays(Number(v))}>
                  <SelectTrigger className="w-28 h-8" data-testid="tstats-days"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="7">{isAr ? '7 أيام' : '7j'}</SelectItem>
                    <SelectItem value="30">{isAr ? '30 يوماً' : '30j'}</SelectItem>
                    <SelectItem value="90">{isAr ? '90 يوماً' : '90j'}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
            {!tstats ? (
              <p className="text-xs text-muted-foreground">{isAr ? 'جارٍ التحميل…' : 'Chargement…'}</p>
            ) : tstats.total_orders === 0 ? (
              <p className="text-xs text-muted-foreground" data-testid="tstats-empty">{isAr ? 'لا طلبات على الطاولات في هذه الفترة' : 'Aucune commande'}</p>
            ) : (
              <>
                <div className="flex gap-4 text-xs">
                  <span data-testid="tstat-total-orders">{isAr ? 'الطلبات' : 'Commandes'}: <b>{tstats.total_orders}</b></span>
                  <span data-testid="tstat-total-revenue">{isAr ? 'الإيراد المحصَّل' : 'Revenu encaisse'}: <b dir="ltr">{tstats.total_revenue} {isAr ? 'دج' : 'DA'}</b></span>
                </div>
                <div className="border rounded overflow-x-auto">
                  <table className="w-full text-xs">
                    <thead>
                      <tr className="bg-muted text-muted-foreground">
                        <th className="p-1.5 text-right font-medium">{isAr ? 'الطاولة' : 'Table'}</th>
                        <th className="p-1.5 text-center font-medium">{isAr ? 'طلبات' : 'Cmd'}</th>
                        <th className="p-1.5 text-center font-medium">{isAr ? 'طلب/يوم' : 'Cmd/j'}</th>
                        <th className="p-1.5 text-center font-medium">{isAr ? 'متوسط الفاتورة' : 'Panier'}</th>
                        <th className="p-1.5 text-center font-medium">{isAr ? 'مدة الجلسة' : 'Duree'}</th>
                        <th className="p-1.5 text-center font-medium">{isAr ? 'الإيراد' : 'Revenu'}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(tstats.tables || []).map(r => (
                        <tr key={r.table_id} className="border-t" data-testid={`tstat-row-${r.table_id}`}>
                          <td className="p-1.5 font-medium">{r.table_name}</td>
                          <td className="p-1.5 text-center">{r.orders}</td>
                          <td className="p-1.5 text-center" dir="ltr">{r.orders_per_day}</td>
                          <td className="p-1.5 text-center" dir="ltr">{r.avg_bill}</td>
                          <td className="p-1.5 text-center" dir="ltr">{r.avg_duration_min} {isAr ? 'د' : 'min'}</td>
                          <td className="p-1.5 text-center font-mono" dir="ltr">{r.revenue}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </CardContent>
        </Card>

        {/* p369: أداء النوادل — طلبات/إيراد/زمن الجلسة لكل موظف (نفس فترة دوران الطاولات) */}
        {wstats && wstats.total_waiters > 0 && (
          <Card data-testid="waiter-stats">
            <CardContent className="p-3 space-y-2">
              <h2 className="font-semibold text-sm flex items-center gap-2">
                <UtensilsCrossed className="h-4 w-4" />{isAr ? 'أداء النوادل' : 'Performance serveurs'}
                <span className="text-xs text-muted-foreground font-normal">({tstatsDays} {isAr ? 'يوماً' : 'j'})</span>
                <Button variant="outline" size="sm" className="h-7 px-2 ms-auto" onClick={downloadWsPdf} data-testid="ws-pdf-btn">
                  <Download className="h-3.5 w-3.5" />
                </Button>
                <Button variant="outline" size="sm" className="h-7 px-2 text-[10px]" onClick={downloadWsCsv} data-testid="ws-csv-btn"
                  title={isAr ? 'تصدير CSV (Excel)' : 'Exporter CSV'}>
                  CSV
                </Button>
              </h2>
              <div className="border rounded overflow-x-auto">
                <table className="w-full text-xs">
                  <thead>
                    <tr className="bg-muted text-muted-foreground">
                      <th className="p-1.5 text-right font-medium">{isAr ? 'الموظف' : 'Employe'}</th>
                      <th className="p-1.5 text-center font-medium">{isAr ? 'طلبات' : 'Cmd'}</th>
                      <th className="p-1.5 text-center font-medium">{isAr ? 'ملغاة' : 'Annul.'}</th>
                      <th className="p-1.5 text-center font-medium">{isAr ? 'متوسط الفاتورة' : 'Panier'}</th>
                      <th className="p-1.5 text-center font-medium">{isAr ? 'مدة الجلسة' : 'Duree'}</th>
                      <th className="p-1.5 text-center font-medium">{isAr ? 'الإيراد المحصَّل' : 'Revenu'}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(wstats.waiters || []).map((w, i) => (
                      <tr key={i} className="border-t" data-testid={`wstat-row-${i}`}>
                        <td className="p-1.5 font-medium">{w.name}</td>
                        <td className="p-1.5 text-center">{w.orders}</td>
                        <td className={`p-1.5 text-center ${w.cancelled > 0 ? 'text-red-600 font-bold' : ''}`}>{w.cancelled}</td>
                        <td className="p-1.5 text-center" dir="ltr">{w.avg_bill}</td>
                        <td className="p-1.5 text-center" dir="ltr">{w.avg_duration_min} {isAr ? 'د' : 'min'}</td>
                        <td className="p-1.5 text-center font-mono" dir="ltr">{w.revenue}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>
        )}

        {/* p371: تقرير إقفال اليوم (Z) */}
        <Card data-testid="zreport-card">
          <CardContent className="p-3 space-y-2">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <h2 className="font-semibold text-sm flex items-center gap-2">
                <Banknote className="h-4 w-4" />{isAr ? 'تقرير إقفال اليوم (Z)' : 'Rapport Z'}
              </h2>
              <div className="flex items-center gap-1">
                <input type="date" value={zdate} onChange={e => setZdate(e.target.value)}
                  className="border rounded h-8 px-2 text-xs bg-background" data-testid="z-date" />
                <Button size="sm" variant="outline" className="h-8" data-testid="z-print-btn"
                  disabled={!zrep || (zrep.orders === 0 && zrep.cancelled === 0)}
                  onClick={() => { setPrintMode('z'); setTimeout(() => { try { window.print(); } catch (_e) {} }, 300); }}>
                  <Printer className="h-3.5 w-3.5 ml-1" />{isAr ? 'طباعة' : 'Imprimer'}
                </Button>
                <Button size="sm" variant="outline" className="h-8" data-testid="z-pdf-btn"
                  title={isAr ? 'تنزيل التقرير PDF' : 'Telecharger PDF'}
                  disabled={!zrep || (zrep.orders === 0 && zrep.cancelled === 0)}
                  onClick={downloadZPdf}>
                  <Download className="h-3.5 w-3.5" />
                </Button>
                <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="z-csv-btn"
                  title={isAr ? 'تصدير CSV (Excel)' : 'Exporter CSV'}
                  disabled={!zrep || (zrep.orders === 0 && zrep.cancelled === 0)}
                  onClick={downloadZCsv}>
                  CSV
                </Button>
              </div>
            </div>
            {!zrep ? (
              <p className="text-xs text-muted-foreground">{isAr ? 'جارٍ التحميل…' : 'Chargement…'}</p>
            ) : zrep.orders === 0 && zrep.cancelled === 0 ? (
              <p className="text-xs text-muted-foreground" data-testid="z-empty">{isAr ? `لا طلبات يوم ${zrep.date}` : 'Aucune commande'}</p>
            ) : (
              <>
                <div className="grid grid-cols-3 sm:grid-cols-5 gap-2 text-center">
                  <div className="border rounded p-1.5"><div className="text-lg font-black" data-testid="z-orders">{zrep.orders}</div><div className="text-[10px] text-muted-foreground">{isAr ? 'طلبات' : 'Cmd'}</div></div>
                  <div className="border rounded p-1.5"><div className="text-lg font-black text-red-600" data-testid="z-cancelled">{zrep.cancelled}</div><div className="text-[10px] text-muted-foreground">{isAr ? 'ملغاة' : 'Annul.'}</div></div>
                  <div className="border rounded p-1.5"><div className="text-lg font-black text-emerald-700" dir="ltr" data-testid="z-revenue">{zrep.revenue}</div><div className="text-[10px] text-muted-foreground">{isAr ? 'الإيراد المحصَّل' : 'Revenu'}</div></div>
                  <div className="border rounded p-1.5"><div className="text-lg font-black" dir="ltr" data-testid="z-discounts">{zrep.discounts}</div><div className="text-[10px] text-muted-foreground">{isAr ? 'الخصومات' : 'Remises'}</div></div>
                  <div className="border rounded p-1.5"><div className="text-lg font-black" dir="ltr" data-testid="z-avg">{zrep.avg_order}</div><div className="text-[10px] text-muted-foreground">{isAr ? 'متوسط الطلب' : 'Panier'}</div></div>
                </div>
                {(zrep.by_method || []).length > 0 && (
                  <div className="flex flex-wrap gap-2 text-xs" data-testid="z-methods">
                    {(zrep.by_method || []).map(m => (
                      <span key={m.method} className="border rounded-full px-2 py-1" data-testid={`z-method-${m.method}`}>
                        {m.method === 'cash' ? (isAr ? 'كاش' : 'Especes') : m.method === 'card' ? (isAr ? 'بطاقة' : 'Carte') : (isAr ? 'آجل' : 'Credit')}: <b dir="ltr">{m.amount}</b> ({m.count})
                      </span>
                    ))}
                  </div>
                )}
                {(zrep.top_dishes || []).length > 0 && (
                  <div className="text-xs" data-testid="z-dishes">
                    <span className="text-muted-foreground">{isAr ? 'الأكثر طلباً: ' : 'Top: '}</span>
                    {(zrep.top_dishes || []).slice(0, 5).map((d, i) => (
                      <span key={i} className="inline-block bg-muted rounded-full px-2 py-0.5 ml-1 mb-1" data-testid={`z-dish-${i}`}>{d.name} ×{d.qty}</span>
                    ))}
                  </div>
                )}
              </>
            )}
          </CardContent>
        </Card>

        {/* p374: منحنى إيرادات المطعم متعدد الأيام — أعمدة CSS بسيطة */}
        <Card data-testid="trend-card">
          <CardContent className="p-3 space-y-2">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <h2 className="font-semibold text-sm flex items-center gap-2">
                <Banknote className="h-4 w-4" />{isAr ? 'منحنى الإيرادات المحصَّلة' : 'Tendance revenus'}
                <span className="text-xs text-muted-foreground font-normal">(<span dir="ltr" data-testid="trend-total-revenue">{trend ? trend.total_revenue : '…'}</span> {isAr ? 'دج' : 'DA'})</span>
              </h2>
              {/* p474: قائمة تصدير مدمجة للموبايل/التابلت فقط — شريط الديسكتوب يبقى كما هو حرفيًا (lg وما فوق) */}
              <details className="lg:hidden relative" data-testid="rep-export-menu">
                <summary className="list-none cursor-pointer h-8 px-2 text-[10px] border rounded-md inline-flex items-center gap-1 select-none">
                  {isAr ? 'تصدير ▾' : 'Exporter ▾'}
                </summary>
                <div className="absolute left-0 z-30 mt-1 w-56 bg-popover border rounded-md shadow-md p-2 space-y-1" data-testid="rep-export-panel">
                  <div className="flex items-center gap-1">
                    <input type="date" value={repFrom} onChange={(e) => setRepFrom(e.target.value)} data-testid="rep-from-input-m"
                      className="h-8 px-1 text-[10px] border rounded-md bg-background w-full" title={isAr ? 'من تاريخ' : 'Du'} />
                    <input type="date" value={repTo} onChange={(e) => setRepTo(e.target.value)} data-testid="rep-to-input-m"
                      className="h-8 px-1 text-[10px] border rounded-md bg-background w-full" title={isAr ? 'إلى تاريخ' : 'Au'} />
                  </div>
                  <Button size="sm" variant="outline" className="w-full justify-start h-8 px-2 text-[10px]" data-testid="rep-menu-pdf" onClick={downloadTrendPdf}>PDF</Button>
                  <Button size="sm" variant="outline" className="w-full justify-start h-8 px-2 text-[10px]" data-testid="rep-menu-idle" onClick={downloadIdleCsv}>{isAr ? 'الطاولات الخاملة' : 'Inact.'}</Button>
                  <Button size="sm" variant="outline" className="w-full justify-start h-8 px-2 text-[10px]" data-testid="rep-menu-tperf" onClick={downloadTablesPerfCsv}>{isAr ? 'أداء الطاولات' : 'Tables'}</Button>
                  <Button size="sm" variant="outline" className="w-full justify-start h-8 px-2 text-[10px]" data-testid="rep-menu-wdays" onClick={downloadWdaysCsv}>{isAr ? 'أيام الأسبوع' : 'Jours'}</Button>
                  <Button size="sm" variant="outline" className="w-full justify-start h-8 px-2 text-[10px]" data-testid="rep-menu-paym" onClick={downloadPaymCsv}>{isAr ? 'طرق الدفع' : 'Paie.'}</Button>
                  <Button size="sm" variant="outline" className="w-full justify-start h-8 px-2 text-[10px]" data-testid="rep-menu-discpdf" onClick={downloadDiscPdf}>{isAr ? 'خصومات PDF' : 'Remises PDF'}</Button>
                  <Button size="sm" variant="outline" className="w-full justify-start h-8 px-2 text-[10px]" data-testid="rep-menu-disc" onClick={downloadDiscCsv}>{isAr ? 'خصومات' : 'Remises'}</Button>
                  <Button size="sm" variant="outline" className="w-full justify-start h-8 px-2 text-[10px]" data-testid="rep-menu-hours" onClick={downloadHoursCsv}>{isAr ? 'ساعات' : 'Heures'}</Button>
                  <Button size="sm" variant="outline" className="w-full justify-start h-8 px-2 text-[10px]" data-testid="rep-menu-aov" onClick={downloadAovCsv}>{isAr ? 'متوسط الطلب' : 'AOV'}</Button>
                  <Button size="sm" variant="outline" className="w-full justify-start h-8 px-2 text-[10px]" data-testid="rep-menu-trend" onClick={downloadTrendCsv}>CSV</Button>
                  <Select value={String(trendDays)} onValueChange={v => setTrendDays(Number(v))}>
                    <SelectTrigger className="w-full h-8" data-testid="rep-menu-days"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="7">7</SelectItem>
                      <SelectItem value="14">14</SelectItem>
                      <SelectItem value="30">30</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
              </details>
              <div className="hidden lg:flex items-center gap-1">
                <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="trend-pdf-btn" onClick={downloadTrendPdf}
                  title={isAr ? 'تنزيل PDF' : 'Telecharger PDF'}>
                  PDF
                </Button>
                <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="idle-csv-btn" onClick={downloadIdleCsv}
                  title={isAr ? 'الطاولات الخاملة CSV' : 'Tables inactives CSV'}>
                  {isAr ? 'خاملة' : 'Inact.'}
                </Button>
                <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="tperf-csv-btn" onClick={downloadTablesPerfCsv}
                  title={isAr ? 'أداء الطاولات CSV' : 'Tables CSV'}>
                  {isAr ? 'طاولات' : 'Tables'}
                </Button>
                <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="wdays-csv-btn" onClick={downloadWdaysCsv}
                  title={isAr ? 'المبيعات حسب يوم الأسبوع CSV' : 'Ventes par jour CSV'}>
                  {isAr ? 'أيام' : 'Jours'}
                </Button>
                <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="paym-csv-btn" onClick={downloadPaymCsv}
                  title={isAr ? 'توزيع طرق الدفع CSV' : 'Paiements CSV'}>
                  {isAr ? 'دفع' : 'Paie.'}
                </Button>
                <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="disc-pdf-btn" onClick={downloadDiscPdf}
                  title={isAr ? 'تقرير الخصومات PDF' : 'Remises PDF'}>
                  {isAr ? 'خصومات PDF' : 'Remises PDF'}
                </Button>
                <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="disc-csv-btn" onClick={downloadDiscCsv}
                  title={isAr ? 'تقرير الخصومات CSV' : 'Remises CSV'}>
                  {isAr ? 'خصومات' : 'Remises'}
                </Button>
                <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="hours-csv-btn" onClick={downloadHoursCsv}
                  title={isAr ? 'المبيعات حسب الساعة CSV' : 'Ventes par heure CSV'}>
                  {isAr ? 'ساعات' : 'Heures'}
                </Button>
                <input type="date" value={repFrom} onChange={(e) => setRepFrom(e.target.value)} data-testid="rep-from-input"
                  className="h-8 px-1 text-[10px] border rounded-md bg-background" title={isAr ? 'من تاريخ (للتقارير)' : 'Du (rapports)'} />
                <input type="date" value={repTo} onChange={(e) => setRepTo(e.target.value)} data-testid="rep-to-input"
                  className="h-8 px-1 text-[10px] border rounded-md bg-background" title={isAr ? 'إلى تاريخ (للتقارير)' : 'Au (rapports)'} />
                <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="aov-csv-btn" onClick={downloadAovCsv}
                  title={isAr ? 'متوسط قيمة الطلب اليومي CSV' : 'Panier moyen CSV'}>
                  {isAr ? 'متوسط' : 'AOV'}
                </Button>
                <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="trend-csv-btn" onClick={downloadTrendCsv}
                  title={isAr ? 'تصدير CSV (Excel)' : 'Exporter CSV'}>
                  CSV
                </Button>
                <Select value={String(trendDays)} onValueChange={v => setTrendDays(Number(v))}>
                  <SelectTrigger className="w-24 h-8" data-testid="trend-days"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="7">7</SelectItem>
                    <SelectItem value="14">14</SelectItem>
                    <SelectItem value="30">30</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
            {!trend ? (
              <p className="text-xs text-muted-foreground">{isAr ? 'جارٍ التحميل…' : 'Chargement…'}</p>
            ) : (
              <div className="flex items-end gap-1 h-28" dir="ltr" data-testid="trend-bars">
                {(trend.series || []).map(s => {
                  const mx = Math.max(1, ...(trend.series || []).map(x => x.revenue || 0));
                  const h = Math.max(2, Math.round(((s.revenue || 0) / mx) * 72));
                  return (
                    <div key={s.date} className="flex-1 flex flex-col items-center justify-end gap-0.5 h-full"
                      title={`${s.date}: ${s.revenue} (${s.orders})`}>
                      <div className="text-[9px] text-muted-foreground" dir="ltr">{s.revenue || ''}</div>
                      <div className="w-full bg-emerald-600/70 rounded-t" style={{ height: `${h}px` }} data-testid={`trend-bar-${s.date}`} />
                      <div className="text-[9px] text-muted-foreground" dir="ltr">{s.date.slice(5)}</div>
                    </div>
                  );
                })}
              </div>
            )}
          </CardContent>
        </Card>

        {/* p380: تقرير فترة مخصصة (من/إلى) */}
        <Card data-testid="period-card">
          <CardContent className="p-3 space-y-2">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <h2 className="font-semibold text-sm flex items-center gap-2">
                <CalendarClock className="h-4 w-4" />{isAr ? 'تقرير فترة مخصصة' : 'Rapport periode'}
              </h2>
              <div className="flex items-center gap-1">
                <input type="date" value={pFrom} onChange={e => setPFrom(e.target.value)}
                  className="border rounded h-8 px-2 text-xs bg-background" data-testid="period-from" />
                <span className="text-xs text-muted-foreground">←</span>
                <input type="date" value={pTo} onChange={e => setPTo(e.target.value)}
                  className="border rounded h-8 px-2 text-xs bg-background" data-testid="period-to" />
                <Button size="sm" className="h-8" onClick={loadPeriod} disabled={pLoading} data-testid="period-run">
                  {isAr ? 'عرض' : 'Voir'}
                </Button>
                <Button size="sm" variant={pCompare ? 'default' : 'outline'} className="h-8" data-testid="period-compare-toggle"
                  title={isAr ? 'قارن بالفترة السابقة' : 'Comparer periode prec.'}
                  onClick={() => { const v = !pCompare; setPCompare(v); if (period) loadPeriod(v); }}>
                  <Percent className="h-3.5 w-3.5" />
                </Button>
                <Button size="sm" variant="outline" className="h-8" data-testid="period-pdf-btn"
                  title={isAr ? 'تنزيل PDF' : 'Telecharger PDF'}
                  disabled={!period || period.orders === 0} onClick={downloadPeriodPdf}>
                  <Download className="h-3.5 w-3.5" />
                </Button>
                <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="period-csv-btn"
                  title={isAr ? 'تصدير CSV (Excel)' : 'Exporter CSV'}
                  disabled={!period || period.orders === 0} onClick={downloadPeriodCsv}>
                  CSV
                </Button>
              </div>
            </div>
            {period && (
              <>
                <div className="grid grid-cols-4 gap-2 text-center">
                  <div className="border rounded p-1.5"><div className="text-lg font-black" data-testid="period-days">{period.days}</div><div className="text-[10px] text-muted-foreground">{isAr ? 'أيام' : 'Jours'}</div></div>
                  <div className="border rounded p-1.5"><div className="text-lg font-black" data-testid="period-orders">{period.orders}</div><div className="text-[10px] text-muted-foreground">{isAr ? 'طلبات' : 'Cmd'}</div></div>
                  <div className="border rounded p-1.5"><div className="text-lg font-black text-emerald-700" dir="ltr" data-testid="period-revenue">{period.revenue}</div><div className="text-[10px] text-muted-foreground">{isAr ? 'الإيراد المحصَّل' : 'Revenu'}</div></div>
                  <div className="border rounded p-1.5"><div className="text-lg font-black" dir="ltr" data-testid="period-discounts">{period.discounts}</div><div className="text-[10px] text-muted-foreground">{isAr ? 'الخصومات' : 'Remises'}</div></div>
                </div>
                {period.prev && (
                  <div className="flex flex-wrap items-center gap-2 text-[11px]" data-testid="period-compare">
                    <span className="text-muted-foreground">{isAr ? `مقابل (${period.prev.from} ← ${period.prev.to}):` : `vs (${period.prev.from} - ${period.prev.to}):`}</span>
                    <span dir="ltr" data-testid="period-delta-revenue" className={period.delta?.revenue_pct == null ? 'text-muted-foreground' : period.delta.revenue_pct >= 0 ? 'text-emerald-700 font-bold' : 'text-red-600 font-bold'}>
                      {isAr ? 'الإيراد' : 'Rev.'} {period.delta?.revenue_pct == null ? '—' : `${period.delta.revenue_pct > 0 ? '+' : ''}${period.delta.revenue_pct}%`}
                    </span>
                    <span dir="ltr" data-testid="period-delta-orders" className={period.delta?.orders_pct == null ? 'text-muted-foreground' : period.delta.orders_pct >= 0 ? 'text-emerald-700 font-bold' : 'text-red-600 font-bold'}>
                      {isAr ? 'الطلبات' : 'Cmd'} {period.delta?.orders_pct == null ? '—' : `${period.delta.orders_pct > 0 ? '+' : ''}${period.delta.orders_pct}%`}
                    </span>
                  </div>
                )}
                {(period.by_method || []).length > 0 && (
                  <div className="flex flex-wrap gap-2 text-xs" data-testid="period-methods">
                    {(period.by_method || []).map(m => (
                      <span key={m.method} className="border rounded-full px-2 py-1" data-testid={`period-method-${m.method}`}>
                        {m.method === 'cash' ? (isAr ? 'كاش' : 'Especes') : m.method === 'card' ? (isAr ? 'بطاقة' : 'Carte') : (isAr ? 'آجل' : 'Credit')}: <b dir="ltr">{m.amount}</b> ({m.count})
                      </span>
                    ))}
                  </div>
                )}
                {(period.top_dishes || []).length > 0 && (
                  <div className="text-xs" data-testid="period-dishes">
                    <span className="text-muted-foreground">{isAr ? 'الأكثر طلباً: ' : 'Top: '}</span>
                    {(period.top_dishes || []).slice(0, 5).map((d, i) => (
                      <span key={i} className="inline-block bg-muted rounded-full px-2 py-0.5 ml-1 mb-1" data-testid={`period-dish-${i}`}>{d.name} ×{d.qty}</span>
                    ))}
                  </div>
                )}
              </>
            )}
          </CardContent>
        </Card>

        {/* p370: حجوزات الطاولات المسبقة */}
        <Card data-testid="resv-card">
          <CardContent className="p-3 space-y-2">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <h2 className="font-semibold text-sm flex items-center gap-2">
                <CalendarClock className="h-4 w-4" />{isAr ? 'حجوزات الطاولات' : 'Reservations'}
                {(resvList || []).filter(r => r.status === 'booked').length > 0 && (
                  <span className="text-xs text-muted-foreground font-normal" data-testid="resv-booked-count">
                    ({(resvList || []).filter(r => r.status === 'booked').length} {isAr ? 'قائم' : 'actif'})
                  </span>
                )}
              </h2>
              <div className="flex items-center gap-1">
                <Button size="sm" variant="outline" data-testid="resv-pdf-btn" onClick={downloadResvPdf} title={isAr ? 'تقرير الحجوزات PDF' : 'Reservations PDF'}>
                  <Download className="h-4 w-4" />
                </Button>
                <Button size="sm" variant="outline" className="px-2 text-[10px]" data-testid="noshow-csv-btn" onClick={downloadNoshowCsv} title={isAr ? 'اتجاه التغيّب CSV (30 يوم)' : 'No-show CSV (30j)'}>
                  {isAr ? 'تغيّب' : 'NS'}
                </Button>
                <Button size="sm" variant="outline" className="px-2 text-[10px]" data-testid="resv-csv-btn" onClick={downloadResvCsv} title={isAr ? 'تصدير CSV (Excel)' : 'Exporter CSV'}>
                  CSV
                </Button>
                <Button size="sm" variant="outline" data-testid="resv-add" onClick={() => { setResvEditId(null); setResvDlg(true); }}>
                  <Plus className="h-4 w-4 ml-1" />{isAr ? 'حجز جديد' : 'Nouvelle'}
                </Button>
              </div>
            </div>
            {(resvList || []).length === 0 ? (
              <p className="text-xs text-muted-foreground" data-testid="resv-empty">{isAr ? 'لا حجوزات قادمة' : 'Aucune reservation'}</p>
            ) : (
              <div className="space-y-1">
                {(resvList || []).map(r => (
                  <div key={r.id} className="flex items-center justify-between gap-2 border rounded p-2 text-sm" data-testid={`resv-row-${r.id}`}>
                    <div className="min-w-0">
                      <span className="font-semibold">{r.customer_name}</span>
                      <span className="text-muted-foreground text-xs"> — {r.table_name} · {r.party_size} {isAr ? 'أشخاص' : 'pers.'}</span>
                      {/* p384: وسم الحجز الوشيك — ضمن 30 دقيقة القادمة (يتحدث مع نبض الصفحة كل 30ث) */}
                      {r.status === 'booked' && (() => { const ms = new Date(r.reserved_for) - Date.now(); return ms > 0 && ms <= 30 * 60000; })() && (
                        <span className="inline-block bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300 rounded-full px-2 py-0.5 text-[10px] font-bold mr-1 animate-pulse" data-testid={`resv-soon-${r.id}`}>
                          {isAr ? '⏰ قادم قريبًا' : '⏰ Bientot'}
                        </span>
                      )}
                      {/* p402: وسم «ضيف متأخر» — حجز قائم تجاوز موعده (قبل وسم no_show التلقائي عند ساعتين p382) */}
                      {r.status === 'booked' && (() => { const ms = new Date(r.reserved_for) - Date.now(); return ms < 0; })() && (
                        <span className="inline-block bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-300 rounded-full px-2 py-0.5 text-[10px] font-bold mr-1 animate-pulse" data-testid={`resv-late-${r.id}`}>
                          {isAr ? `⚠ متأخر ${Math.max(1, Math.round((Date.now() - new Date(r.reserved_for)) / 60000))}د` : `⚠ Retard ${Math.max(1, Math.round((Date.now() - new Date(r.reserved_for)) / 60000))}min`}
                        </span>
                      )}
                      <div className="text-xs text-muted-foreground" dir="ltr">{new Date(r.reserved_for).toLocaleString('fr-DZ')}</div>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      {r.status === 'booked' ? (
                        <>
                          <Button size="sm" variant="ghost" className="h-7 px-1.5 text-[10px]" onClick={() => openResvEdit(r)}
                            data-testid={`resv-edit-${r.id}`} title={isAr ? 'تعديل الحجز' : 'Modifier'}>
                            ✎
                          </Button>
                          <Button size="sm" variant="outline" className="h-7" onClick={() => resvStatus(r.id, 'seated')} data-testid={`resv-seat-${r.id}`}>{isAr ? 'جلوس' : 'Assis'}</Button>
                          <Button size="sm" variant="ghost" className="h-7" onClick={() => resvStatus(r.id, 'cancelled')} data-testid={`resv-cancel-${r.id}`}><Trash2 className="h-3.5 w-3.5 text-red-500" /></Button>
                        </>
                      ) : (
                        <>
                          <Badge variant={r.status === 'seated' ? 'default' : 'secondary'} data-testid={`resv-status-${r.id}`}>
                            {r.status === 'seated' ? (isAr ? 'جلس' : 'Assis') : r.status === 'cancelled' ? (isAr ? 'ملغي' : 'Annule') : (isAr ? 'لم يحضر' : 'Absent')}
                          </Badge>
                          {(r.status === 'cancelled' || r.status === 'no_show') && (
                            <Button size="sm" variant="ghost" className="h-7 px-1.5" onClick={() => deleteResv(r)}
                              data-testid={`resv-del-${r.id}`} title={isAr ? 'حذف نهائي' : 'Supprimer'}>
                              <Trash2 className="h-3.5 w-3.5 text-red-500" />
                            </Button>
                          )}
                        </>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </CardContent>
        </Card>

        {/* p370: نافذة حجز جديد */}
        <Dialog open={resvDlg} onOpenChange={setResvDlg}>
          <DialogContent className="max-w-sm" data-testid="resv-dialog">
            <DialogHeader><DialogTitle>{isAr ? 'حجز طاولة مسبق' : 'Reserver une table'}</DialogTitle></DialogHeader>
            <div className="space-y-2">
              <Select value={resvTable} onValueChange={setResvTable}>
                <SelectTrigger data-testid="resv-table"><SelectValue placeholder={isAr ? 'الطاولة' : 'Table'} /></SelectTrigger>
                <SelectContent>
                  {tables.map(t => <SelectItem key={t.id} value={t.id}>{t.name}</SelectItem>)}
                </SelectContent>
              </Select>
              <Input value={resvName} onChange={e => setResvName(e.target.value)} placeholder={isAr ? 'اسم الزبون' : 'Nom du client'} data-testid="resv-name" />
              <Input value={resvPhone} onChange={e => setResvPhone(e.target.value)} placeholder={isAr ? 'الهاتف (اختياري)' : 'Tel (optionnel)'} dir="ltr" data-testid="resv-phone" />
              <input type="datetime-local" value={resvWhen} onChange={e => setResvWhen(e.target.value)}
                className="w-full border rounded h-9 px-2 text-sm bg-background" data-testid="resv-when" />
              <Input type="number" min="1" max="50" value={resvSize} onChange={e => setResvSize(e.target.value)} placeholder={isAr ? 'عدد الأشخاص' : 'Couverts'} dir="ltr" data-testid="resv-size" />
              <Button className="w-full" disabled={resvSaving || !resvName.trim() || !resvTable || !resvWhen} onClick={saveResv} data-testid="resv-save">
                {isAr ? 'تأكيد الحجز' : 'Reserver'}
              </Button>
            </div>
          </DialogContent>
        </Dialog>

        {/* p337: الطلبيات المجدولة — لوحة قيد التجهيز مرتبة زمنيًا */}
        <Card data-testid="sched-card">
          <CardContent className="p-3 space-y-2">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <h2 className="font-semibold text-sm flex items-center gap-2">
                <CalendarClock className="h-4 w-4" />{isAr ? 'طلبيات مجدولة (قيد التجهيز)' : 'Commandes planifiees'}
              </h2>
              <Button size="sm" variant="outline" className="h-8 px-2 text-[10px]" data-testid="sched-csv-btn" onClick={downloadSchedCsv}
                title={isAr ? 'تصدير CSV (Excel)' : 'Exporter CSV'}>
                CSV
              </Button>
              <Button size="sm" variant="outline" data-testid="sched-add" onClick={() => { setSchedEditId(null); setSchedDlg(true); loadProducts(); }}>
                <Plus className="h-4 w-4 ml-1" />{isAr ? 'طلبية ليوم محدد' : 'Planifier'}
              </Button>
            </div>
            {schedList.length === 0 ? (
              <p className="text-xs text-muted-foreground" data-testid="sched-empty">{isAr ? 'لا طلبيات مجدولة — سجّل طلبية مناسبة/عرس ليوم محدد وسيذكّرك النظام قبلها بيوم أو ثلاثة' : 'Aucune commande planifiee'}</p>
            ) : (
              <div className="space-y-1">
                {schedList.map(o => (
                  <div key={o.id} className="flex items-center justify-between gap-2 border rounded p-2 text-sm" data-testid={`sched-row-${o.id}`}>
                    <div className="min-w-0">
                      <span className="font-semibold">{o.code}</span>
                      <span className="text-muted-foreground"> — {(o.items || []).length} {isAr ? 'أصناف' : 'articles'} — </span>
                      <span className="font-mono" dir="ltr">{o.total ?? 0}</span>
                      {o.notes ? <div className="text-xs text-amber-700 truncate">{o.notes}</div> : null}
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      <Badge variant={o.due_soon ? 'destructive' : 'secondary'} data-testid={`sched-when-${o.id}`}>
                        {o.scheduled_for ? new Date(o.scheduled_for).toLocaleString('fr-DZ', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) : ''}
                      </Badge>
                      <Button size="sm" variant="ghost" className="h-7 px-1.5 text-[10px]" onClick={() => openSchedEdit(o)}
                        data-testid={`sched-edit-${o.id}`} title={isAr ? 'تعديل الطلبية' : 'Modifier'}>
                        ✎
                      </Button>
                      <Button size="sm" variant="ghost" className="h-7 px-1.5 text-[10px]" onClick={() => postponeSched(o.id)}
                        data-testid={`sched-postpone-${o.id}`} title={isAr ? 'تأجيل يومًا كاملًا' : 'Reporter +1j'}>
                        +1ي
                      </Button>
                      <Button size="sm" variant="ghost" className="h-7 px-1.5 text-[10px] text-red-600" onClick={() => cancelSched(o.id)}
                        data-testid={`sched-cancel-${o.id}`} title={isAr ? 'إلغاء الطلبية' : 'Annuler'}>
                        ✕
                      </Button>
                      <Button size="sm" variant="outline" onClick={() => activateSched(o.id)} data-testid={`sched-activate-${o.id}`}>
                        {isAr ? 'أرسل للمطبخ' : 'Cuisine'}
                      </Button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </CardContent>
        </Card>

        {loading ? <p className="text-muted-foreground">{isAr ? 'جارٍ التحميل...' : 'Chargement...'}</p> : (
          groups.map(g => (
            <div key={g.z || '_'} className="space-y-2">
              {g.z ? <h2 className="font-semibold text-sm text-muted-foreground">{g.z}</h2> : null}
              <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-6 gap-3">
                {g.list.map(t => {
                  const occ = !!t.active_order_id;
                  const ord = activeOrder(t);
                  const mins = ord ? elapsedMin(ord.created_at) : 0;
                  const late = occ && mins >= 15;
                  return (
                    <Card key={t.id}
                      className={`cursor-pointer transition-all hover:shadow-md ${occ ? (late ? 'border-destructive bg-destructive/5' : 'border-amber-500 bg-amber-50/50') : 'border-emerald-500/50'}`}
                      data-testid={`table-card-${t.id}`}
                      onClick={() => setSelTable(t)}>
                      <CardContent className="p-3 text-center space-y-1">
                        <div className="font-bold text-lg">{t.name}</div>
                        <div className="text-xs text-muted-foreground">{t.seats} {isAr ? 'مقاعد' : 'places'}</div>
                        <Badge variant={occ ? (late ? 'destructive' : 'secondary') : 'default'}
                          className={occ ? '' : 'bg-emerald-600'}>
                          {occ ? (isAr ? 'مشغولة' : 'Occupee') : (isAr ? 'فارغة' : 'Libre')}
                        </Badge>
                        {ord && (
                          <div className={`text-xs flex items-center justify-center gap-1 ${late ? 'text-destructive font-bold' : 'text-muted-foreground'}`}>
                            <Clock className="h-3 w-3" /> {mins} {isAr ? 'د' : 'min'}
                          </div>
                        )}
                        {/* p336: حالة الدفع + الإجمالي على البطاقة */}
                        {ord && (
                          <div className="text-xs space-y-0.5">
                            {ord.status === 'pending_payment' || ord.payment_status === 'unpaid'
                              ? <span className="font-bold text-red-600" data-testid={`table-unpaid-${t.id}`}>{isAr ? 'غير مدفوع' : 'Non paye'}</span>
                              : ord.payment_status === 'partial'
                                ? <span className="font-bold text-amber-600" data-testid={`table-partial-${t.id}`}>{isAr ? 'مدفوع جزئياً' : 'Partiel'}</span>
                                : ord.payment_status === 'paid'
                                  ? <span className="font-bold text-emerald-600" data-testid={`table-paid-${t.id}`}>{isAr ? 'مدفوع' : 'Paye'}</span>
                                  : null}
                            {ord.total > 0 && <div className="font-mono text-muted-foreground" dir="ltr">{ord.total} {isAr ? 'دج' : 'DA'}</div>}
                          </div>
                        )}
                      </CardContent>
                    </Card>
                  );
                })}
              </div>
            </div>
          ))
        )}
        {!loading && tables.length === 0 && (
          <p className="text-center text-muted-foreground py-10">{isAr ? 'لا طاولات بعد — أضف أول طاولة أعلاه' : 'Aucune table'}</p>
        )}

        <Dialog open={!!selTable} onOpenChange={(o) => { if (!o) setSelTable(null); }}>
          <DialogContent className="max-w-sm" data-testid="table-dialog">
            <DialogHeader><DialogTitle>{selTable?.name}</DialogTitle></DialogHeader>
            {selTable && (() => {
              const ord = activeOrder(selTable);
              return (
                <div className="space-y-3">
                  {ord ? (
                    <>
                      <div className="text-sm">
                        <span className="font-semibold">{ord.code}</span>
                        <span className="text-muted-foreground"> — {ord.waiter_name || '-'}</span>
                      </div>
                      <ul className="text-sm space-y-1 border rounded p-2 max-h-48 overflow-y-auto">
                        {(ord.items || []).map((it, i) => (
                          <li key={i} className="flex justify-between gap-2">
                            <span>{it.product_name}{it.note ? <span className="text-xs text-amber-700"> ({it.note})</span> : null}</span>
                            <span className="font-mono">×{it.quantity}</span>
                          </li>
                        ))}
                      </ul>
                      {/* p336: الفاتورة الموحدة — الإجمالي + حالة الدفع + تأكيد الدفع */}
                      <div className="flex items-center justify-between text-sm border rounded p-2" data-testid="table-bill">
                        <span className="font-bold">{isAr ? 'الإجمالي' : 'Total'}: {ord.discount_amount > 0 ? (
                          <>
                            <span className="font-mono line-through text-muted-foreground text-xs" dir="ltr">{ord.total}</span>{' '}
                            <span className="font-mono text-emerald-700" dir="ltr" data-testid="table-final-total">{ord.final_total} {isAr ? 'دج' : 'DA'}</span>
                          </>
                        ) : (
                          <span className="font-mono" dir="ltr">{ord.total ?? 0} {isAr ? 'دج' : 'DA'}</span>
                        )}</span>
                        {ord.payment_status === 'paid'
                          ? <Badge className="bg-emerald-600">{isAr ? 'مدفوع' : 'Paye'}</Badge>
                          : ord.payment_status === 'partial'
                            ? <Badge className="bg-amber-500" data-testid="table-partial">{isAr ? 'مدفوع جزئياً' : 'Partiel'}</Badge>
                            : (ord.payment_status === 'unpaid' || ord.status === 'pending_payment')
                              ? <Badge variant="destructive">{isAr ? 'غير مدفوع' : 'Non paye'}</Badge>
                              : <Badge variant="secondary">{isAr ? 'يُدفع عند الإنهاء' : 'A la cloture'}</Badge>}
                      </div>
                      {/* p337: خصم على الفاتورة — نسبة/مبلغ مباشر أو كود كوبون */}
                      <div className="border rounded p-2 space-y-2" data-testid="table-discount">
                        {ord.discount_amount > 0 ? (
                          <div className="flex items-center justify-between text-sm">
                            <span className="text-emerald-700 font-semibold" data-testid="table-disc-applied">
                              {isAr ? 'خصم' : 'Remise'}: <span dir="ltr">{ord.discount?.type === 'percent' ? `${ord.discount.value}%` : `${ord.discount_amount} ${isAr ? 'دج' : 'DA'}`}</span>
                              {ord.discount?.code ? <span className="text-xs text-muted-foreground"> ({ord.discount.code})</span> : null}
                            </span>
                            <Button variant="ghost" size="sm" onClick={() => removeDiscount(ord.id)} data-testid="table-disc-remove">
                              <Trash2 className="h-3.5 w-3.5 text-red-500" />
                            </Button>
                          </div>
                        ) : (
                          <div className="flex items-center gap-1">
                            <Select value={discType} onValueChange={setDiscType}>
                              <SelectTrigger className="w-20 h-8" data-testid="table-disc-type"><SelectValue /></SelectTrigger>
                              <SelectContent>
                                <SelectItem value="percent">%</SelectItem>
                                <SelectItem value="amount">{isAr ? 'دج' : 'DA'}</SelectItem>
                              </SelectContent>
                            </Select>
                            <Input value={discValue} onChange={e => setDiscValue(e.target.value)} type="number" min="0"
                              className="w-20 h-8" dir="ltr" placeholder="0" data-testid="table-disc-value" />
                            <Input value={discCode} onChange={e => setDiscCode(e.target.value)}
                              className="flex-1 h-8" placeholder={isAr ? 'أو كود كوبون' : 'ou coupon'} data-testid="table-disc-code" />
                            <Button size="sm" variant="outline" className="h-8" onClick={() => applyDiscount(ord.id)} data-testid="table-disc-apply">
                              <Percent className="h-3.5 w-3.5" />
                            </Button>
                          </div>
                        )}
                      </div>
                      {ord.payment_status !== 'paid' && (
                        <Button variant="outline" className="w-full min-h-[44px]" onClick={() => payOrder(ord.id)} data-testid="table-pay-btn">
                          <Banknote className="h-4 w-4 ml-1" />{isAr ? 'تأكيد الدفع (كاش)' : 'Confirmer paiement'}
                        </Button>
                      )}
                      {/* p366: تقسيم الفاتورة — اختر العناصر وادفعها كدفعة مستقلة */}
                      {ord.payment_status !== 'paid' && (ord.items || []).length > 1 && (
                        <div className="border rounded p-2 space-y-2" data-testid="split-box">
                          <Button variant="ghost" size="sm" className="w-full" data-testid="split-toggle"
                            onClick={() => { setSplitOpen(!splitOpen); setSplitSel([]); }}>
                            <Scissors className="h-3.5 w-3.5 ml-1" />{isAr ? 'تقسيم الفاتورة' : 'Diviser addition'}
                          </Button>
                          {splitOpen && (
                            <>
                              {ord.paid_amount > 0 && (
                                <div className="text-xs text-muted-foreground flex justify-between" data-testid="split-progress">
                                  <span>{isAr ? 'المدفوع' : 'Paye'}: <span dir="ltr">{ord.paid_amount}</span></span>
                                  <span>{isAr ? 'المتبقي' : 'Reste'}: <span dir="ltr" className="font-bold text-red-600">{ord.remaining_total}</span></span>
                                </div>
                              )}
                              <div className="space-y-1">
                                {(ord.items || []).map((it, i) => it.paid ? (
                                  <div key={i} className="flex justify-between text-xs text-muted-foreground line-through px-1" data-testid={`split-paid-${i}`}>
                                    <span>{it.product_name} ×{it.quantity}</span>
                                    <span>{isAr ? 'مدفوع' : 'paye'}</span>
                                  </div>
                                ) : (
                                  <Button key={i} variant={splitSel.includes(i) ? 'default' : 'outline'} size="sm"
                                    className="w-full justify-between h-8" data-testid={`split-item-${i}`}
                                    onClick={() => toggleSplitItem(i)}>
                                    <span>{it.product_name} ×{it.quantity}</span>
                                    <span className="font-mono" dir="ltr">{Math.round((it.quantity || 0) * (it.unit_price || 0) * 100) / 100}</span>
                                  </Button>
                                ))}
                              </div>
                              <div className="flex items-center gap-1">
                                <Select value={splitMethod} onValueChange={setSplitMethod}>
                                  <SelectTrigger className="w-24 h-8" data-testid="split-method"><SelectValue /></SelectTrigger>
                                  <SelectContent>
                                    <SelectItem value="cash">{isAr ? 'كاش' : 'Especes'}</SelectItem>
                                    <SelectItem value="card">{isAr ? 'بطاقة' : 'Carte'}</SelectItem>
                                  </SelectContent>
                                </Select>
                                <Button size="sm" className="flex-1 h-8" disabled={!splitSel.length || splitPaying}
                                  onClick={() => paySplit(ord)} data-testid="split-pay-btn">
                                  {isAr ? 'دفع المحدد' : 'Payer la selection'}
                                </Button>
                              </div>
                            </>
                          )}
                        </div>
                      )}
                      {/* p396: نقل الطلب النشط إلى طاولة حرة أخرى */}
                      {(tables || []).filter(t => t.id !== selTable.id && t.status !== 'occupied').length > 0 && (
                        <div className="flex items-center gap-1" data-testid="order-move-box">
                          <Select value={moveTarget} onValueChange={setMoveTarget}>
                            <SelectTrigger className="flex-1 h-9" data-testid="order-move-select"><SelectValue placeholder={isAr ? 'نقل إلى طاولة…' : 'Deplacer vers…'} /></SelectTrigger>
                            <SelectContent>
                              {(tables || []).filter(t => t.id !== selTable.id && t.status !== 'occupied').map(t => (
                                <SelectItem key={t.id} value={t.id} data-testid={`order-move-opt-${t.id}`}>{t.name}</SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                          <Button size="sm" variant="outline" className="h-9" disabled={!moveTarget} onClick={() => moveOrder(ord)} data-testid="order-move-btn">
                            {isAr ? 'نقل' : 'Deplacer'}
                          </Button>
                        </div>
                      )}
                      <Button variant="outline" className="w-full min-h-[44px]" onClick={() => printReceipt(ord.id)} data-testid="receipt-print-btn">
                        <Printer className="h-4 w-4 ml-1" />{isAr ? 'طباعة فاتورة الزبون' : 'Imprimer le recu'}
                      </Button>
                      <Button variant="outline" className="w-full min-h-[44px]" onClick={() => downloadReceiptPdf(ord.id, ord.code)} data-testid="receipt-pdf-btn">
                        <Download className="h-4 w-4 ml-1" />{isAr ? 'تحميل الفاتورة PDF' : 'Telecharger PDF'}
                      </Button>
                      <Button className="w-full min-h-[44px]" onClick={() => checkout(selTable)} data-testid="table-checkout-btn">
                        {isAr ? 'إنهاء وتحرير الطاولة' : 'Cloturer et liberer'}
                      </Button>
                    </>
                  ) : (
                    <p className="text-sm text-muted-foreground">{isAr ? 'الطاولة فارغة — أنشئ طلبًا من نقطة البيع' : 'Table libre — commande via le POS'}</p>
                  )}
                  {/* p311: رمز QR للطلب من الطاولة */}
                  <div className="border rounded p-3 flex flex-col items-center gap-2" data-testid={`table-qr-${selTable.id}`}>
                    <QRCodeCanvas value={`${window.location.origin}/r/${user?.tenant_id}/${selTable.id}`} size={140} />  {/* p325: رمز مطبوع دائم — المسح ينشئ رابط طلب مؤقتًا */}
                    <p className="text-[11px] text-muted-foreground text-center break-all" dir="ltr">{`${window.location.origin}/r/${user?.tenant_id}/${selTable.id}`}</p>
                    <Button variant="outline" size="sm" className="w-full"
                      data-testid={`table-qr-copy-${selTable.id}`}
                      onClick={() => { try { navigator.clipboard.writeText(`${window.location.origin}/r/${user?.tenant_id}/${selTable.id}`); toast.success(isAr ? 'نُسخ الرابط' : 'Lien copie'); } catch (_e) {} }}>
                      <Copy className="h-4 w-4 ml-1" />{isAr ? 'نسخ رابط الطلب' : 'Copier le lien'}
                    </Button>
                    {/* p325: الرمز المطبوع دائم — روابط الطلب المؤقتة تموت عند تحرير الطاولة */}
                    <p className="text-[11px] text-amber-700 dark:text-amber-400 text-center">
                      {isAr ? 'هذا الرمز دائم — اطبعه مرة واحدة. كل مسح ينشئ رابط طلب مؤقتًا يموت تلقائيًا بعد الدفع، فلا يمكن لزبون قديم الطلب من بيته' : 'QR permanent — lien de commande temporaire'}
                    </p>
                    <Button variant="outline" size="sm" className="w-full"
                      data-testid={`table-qr-rotate-${selTable.id}`}
                      onClick={async () => {
                        try {
                          await apiClient.post(`/restaurant/tables/${selTable.id}/rotate-qr`);
                          toast.success(isAr ? 'جُدّد الرابط — الرابط السابق مات فورًا' : 'Lien renouvele');
                          setSelTable(null);
                          fetchAll();
                        } catch (_e) { toast.error(isAr ? 'فشل التجديد' : 'Echec'); }
                      }}>
                      <RefreshCw className="h-4 w-4 ml-1" />{isAr ? 'تجديد الرابط الآن' : 'Renouveler le lien'}
                    </Button>
                  </div>
                  <Button variant="outline" className="w-full text-destructive" onClick={() => deleteTable(selTable)} data-testid={`table-delete-${selTable.id}`}>
                    <Trash2 className="h-4 w-4 ml-1" />{isAr ? 'حذف الطاولة' : 'Supprimer'}
                  </Button>
                </div>
              );
            })()}
          </DialogContent>
        </Dialog>

        {/* p337: تسجيل طلبية مجدولة ليوم محدد */}
        <Dialog open={schedDlg} onOpenChange={setSchedDlg}>
          <DialogContent className="max-w-md" data-testid="sched-dialog">
            <DialogHeader><DialogTitle>{isAr ? 'طلبية مجدولة ليوم محدد' : 'Commande planifiee'}</DialogTitle></DialogHeader>
            <div className="space-y-3">
              <div>
                <label className="text-xs text-muted-foreground">{isAr ? 'موعد التجهيز' : 'Date de preparation'}</label>
                <Input type="datetime-local" value={schedWhen} onChange={e => setSchedWhen(e.target.value)} dir="ltr" data-testid="sched-when" />
              </div>
              <div className="flex gap-2">
                <Select value={schedRemind} onValueChange={setSchedRemind}>
                  <SelectTrigger className="flex-1" data-testid="sched-remind"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="1">{isAr ? 'تذكير قبل يوم' : 'Rappel J-1'}</SelectItem>
                    <SelectItem value="3">{isAr ? 'تذكير قبل 3 أيام' : 'Rappel J-3'}</SelectItem>
                  </SelectContent>
                </Select>
                <Input value={schedPhone} onChange={e => setSchedPhone(e.target.value)} placeholder={isAr ? 'هاتف الزبون' : 'Tel'} className="flex-1" dir="ltr" data-testid="sched-phone" />
              </div>
              <Input value={schedNotes} onChange={e => setSchedNotes(e.target.value)} placeholder={isAr ? 'ملاحظات (مناسبة، عنوان...)' : 'Notes'} data-testid="sched-notes" />
              <Input value={prodSearch} onChange={e => setProdSearch(e.target.value)} placeholder={isAr ? 'ابحث عن صنف لإضافته...' : 'Chercher un article...'} data-testid="sched-prod-search" />
              {prodSearch.trim() && (
                <div className="max-h-40 overflow-y-auto border rounded divide-y">
                  {products.filter(p => (p.name_ar || p.name || '').includes(prodSearch.trim())).slice(0, 12).map(p => (
                    <button key={p.id} type="button" className="w-full text-right px-2 py-1.5 text-sm hover:bg-muted flex justify-between"
                      onClick={() => { addSchedItem(p); setProdSearch(''); }} data-testid={`sched-prod-${p.id}`}>
                      <span>{p.name_ar || p.name}</span>
                      <span className="font-mono text-muted-foreground" dir="ltr">{p.retail_price}</span>
                    </button>
                  ))}
                </div>
              )}
              {schedItems.length > 0 && (
                <ul className="border rounded divide-y text-sm" data-testid="sched-items">
                  {schedItems.map((it, i) => (
                    <li key={it.product_id} className="flex items-center justify-between px-2 py-1.5">
                      <span>{it.product_name}</span>
                      <span className="flex items-center gap-1">
                        <button type="button" className="w-6 h-6 border rounded" onClick={() => setSchedItems(prev => prev.map((x, j) => j === i ? { ...x, quantity: Math.max(1, x.quantity - 1) } : x))}>-</button>
                        <b className="w-6 text-center">{it.quantity}</b>
                        <button type="button" className="w-6 h-6 border rounded" onClick={() => setSchedItems(prev => prev.map((x, j) => j === i ? { ...x, quantity: x.quantity + 1 } : x))}>+</button>
                        <button type="button" className="text-red-500 mr-1" onClick={() => setSchedItems(prev => prev.filter((_, j) => j !== i))} data-testid={`sched-item-del-${i}`}>
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              <Button className="w-full" onClick={submitSched} data-testid="sched-submit">
                <CalendarClock className="h-4 w-4 ml-1" />{isAr ? 'تسجيل الطلبية' : 'Enregistrer'}
              </Button>
            </div>
          </DialogContent>
        </Dialog>
        {/* p372: فاتورة الزبون — مخفية على الشاشة، تظهر عند الطبع فقط */}
        {printMode === 'receipt' && receipt && (
          <div id="receipt-print" className="hidden print:block" dir="rtl" data-testid="receipt-print">
            <style>{`@media print { body * { visibility: hidden; } #receipt-print, #receipt-print * { visibility: visible; } #receipt-print { position: absolute; inset: 0; background: #fff; color: #000; padding: 24px; font-family: monospace; } }`}</style>
            <div style={{ textAlign: 'center', borderBottom: '2px dashed #000', paddingBottom: 8, marginBottom: 8 }}>
              <div style={{ fontSize: 22, fontWeight: 900 }} data-testid="receipt-store">{receipt.store_name || ''}</div>
              <div style={{ fontSize: 16 }}>{isAr ? 'فاتورة زبون' : 'Recu client'}</div>
              <div style={{ fontSize: 14 }} data-testid="receipt-code">{receipt.code}{receipt.table_name ? ` · ${receipt.table_name}` : ''}</div>
              <div style={{ fontSize: 13 }}>{receipt.created_at ? new Date(receipt.created_at).toLocaleString('ar-DZ') : ''}{receipt.created_by ? ` · ${receipt.created_by}` : ''}</div>
            </div>
            <table style={{ width: '100%', fontSize: 15, borderCollapse: 'collapse' }}>
              <tbody>
                {(receipt.items || []).map((it, i) => (
                  <tr key={i} style={{ borderBottom: '1px solid #ccc' }} data-testid={`receipt-item-${i}`}>
                    <td style={{ padding: '4px 0' }}>×{it.quantity} {it.name}{it.paid ? '' : (isAr ? ' (غير مدفوع)' : ' (non paye)')}</td>
                    <td style={{ textAlign: 'left', fontFamily: 'monospace' }} dir="ltr">{it.total}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div style={{ marginTop: 8, fontSize: 15 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}><span>{isAr ? 'المجموع' : 'Sous-total'}</span><span dir="ltr" data-testid="receipt-total">{receipt.total}</span></div>
              {receipt.discount_amount > 0 && (
                <div style={{ display: 'flex', justifyContent: 'space-between' }}><span>{isAr ? 'الخصم' : 'Remise'}</span><span dir="ltr" data-testid="receipt-discount">-{receipt.discount_amount}</span></div>
              )}
              <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 900, fontSize: 18, borderTop: '2px solid #000', marginTop: 4, paddingTop: 4 }}>
                <span>{isAr ? 'الصافي' : 'Net'}</span><span dir="ltr" data-testid="receipt-final">{receipt.final_total} {isAr ? 'دج' : 'DA'}</span>
              </div>
            </div>
            {(receipt.payments || []).length > 0 && (
              <div style={{ marginTop: 8, borderTop: '1px dashed #000', paddingTop: 6, fontSize: 14 }}>
                {(receipt.payments || []).map((p, i) => (
                  <div key={i} style={{ display: 'flex', justifyContent: 'space-between' }} data-testid={`receipt-pay-${i}`}>
                    <span>{isAr ? ({ cash: 'كاش', card: 'بطاقة', debt: 'دين' }[p.method] || p.method) : p.method}{p.invoice_number ? ` · ${p.invoice_number}` : ''}</span>
                    <span dir="ltr">{p.amount}</span>
                  </div>
                ))}
                <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 700 }}>
                  <span>{isAr ? 'المدفوع' : 'Paye'}</span><span dir="ltr" data-testid="receipt-paid">{receipt.paid_amount}</span>
                </div>
                {receipt.remaining_total > 0 && (
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 700 }}>
                    <span>{isAr ? 'المتبقي' : 'Reste'}</span><span dir="ltr" data-testid="receipt-remaining">{receipt.remaining_total}</span>
                  </div>
                )}
              </div>
            )}
            <div style={{ textAlign: 'center', marginTop: 10, fontSize: 14 }}>{isAr ? 'شكرًا لزيارتكم' : 'Merci de votre visite'}</div>
          </div>
        )}
        {/* p375: تقرير الإقفال للطباعة — مخفي على الشاشة، يظهر عند الطبع فقط */}
        {printMode === 'z' && zrep && (
          <div id="z-print" className="hidden print:block" dir="rtl" data-testid="z-print">
            <style>{`@media print { body * { visibility: hidden; } #z-print, #z-print * { visibility: visible; } #z-print { position: absolute; inset: 0; background: #fff; color: #000; padding: 24px; font-family: monospace; } }`}</style>
            <div style={{ textAlign: 'center', borderBottom: '2px dashed #000', paddingBottom: 8, marginBottom: 8 }}>
              <div style={{ fontSize: 22, fontWeight: 900 }}>{isAr ? 'تقرير إقفال اليوم (Z)' : 'Rapport Z'}</div>
              <div style={{ fontSize: 16 }} data-testid="z-print-date">{zrep.date}</div>
            </div>
            <div style={{ fontSize: 15, lineHeight: 2 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}><span>{isAr ? 'الطلبات' : 'Commandes'}</span><b dir="ltr">{zrep.orders}</b></div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}><span>{isAr ? 'الملغاة' : 'Annulees'}</span><b dir="ltr">{zrep.cancelled}</b></div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}><span>{isAr ? 'الخصومات' : 'Remises'}</span><b dir="ltr">{zrep.discounts}</b></div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}><span>{isAr ? 'متوسط الطلب' : 'Panier moyen'}</span><b dir="ltr">{zrep.avg_order}</b></div>
            </div>
            <div style={{ marginTop: 6, borderTop: '1px dashed #000', paddingTop: 6, fontSize: 15 }}>
              {(zrep.by_method || []).map(m => (
                <div key={m.method} style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <span>{m.method === 'cash' ? (isAr ? 'كاش' : 'Especes') : m.method === 'card' ? (isAr ? 'بطاقة' : 'Carte') : (isAr ? 'آجل' : 'Credit')} ({m.count})</span>
                  <b dir="ltr">{m.amount}</b>
                </div>
              ))}
              <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 900, fontSize: 18, borderTop: '2px solid #000', marginTop: 4, paddingTop: 4 }}>
                <span>{isAr ? 'الإيراد المحصَّل (بلا الآجل)' : 'Revenu encaisse'}</span><b dir="ltr" data-testid="z-print-revenue">{zrep.revenue} {isAr ? 'دج' : 'DA'}</b>
              </div>
            </div>
            {(zrep.top_dishes || []).length > 0 && (
              <div style={{ marginTop: 6, borderTop: '1px dashed #000', paddingTop: 6, fontSize: 14 }}>
                <div style={{ fontWeight: 700 }}>{isAr ? 'الأكثر طلبًا:' : 'Top plats:'}</div>
                {(zrep.top_dishes || []).slice(0, 8).map((d, i) => (
                  <div key={i} style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span>{d.name}</span><b dir="ltr">×{d.qty}</b>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
        {/* p643: ورقة طباعة QR — المنيو العام أولًا ثم رمز دائم لكل طاولة (تُطبع مرة واحدة) */}
        {printMode === 'qrsheet' && (
          <div id="qr-print" className="hidden print:block" dir="rtl" data-testid="qr-print">
            <style>{`@media print { body * { visibility: hidden; } #qr-print, #qr-print * { visibility: visible; } #qr-print { position: absolute; inset: 0; background: #fff; color: #000; padding: 16px; font-family: sans-serif; } .qr-cell { break-inside: avoid; } }`}</style>
            <div style={{ textAlign: 'center', borderBottom: '2px solid #000', paddingBottom: 10, marginBottom: 14 }}>
              <div style={{ fontSize: 24, fontWeight: 900 }}>{isAr ? 'رموز QR للزبائن' : 'QR clients'}</div>
              <div style={{ fontSize: 13, color: '#444' }}>{isAr ? 'امسح الرمز بهاتفك — الرموز دائمة ولا تتغير' : 'Scannez avec votre telephone'}</div>
            </div>
            <div className="qr-cell" style={{ textAlign: 'center', border: '3px solid #000', borderRadius: 16, padding: 14, marginBottom: 18, maxWidth: 420, marginInline: 'auto' }}>
              <div style={{ fontSize: 20, fontWeight: 900, marginBottom: 6 }}>{isAr ? 'المنيو العام — تصفح قائمتنا' : 'Menu general'}</div>
              <div style={{ display: 'flex', justifyContent: 'center' }}>
                <QRCodeCanvas value={`${window.location.origin}/tv/menu/${user?.tenant_id}`} size={200} />
              </div>
              <div style={{ fontSize: 11, color: '#555', marginTop: 6, wordBreak: 'break-all' }} dir="ltr">{`${window.location.origin}/tv/menu/${user?.tenant_id}`}</div>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 14 }}>
              {(tables || []).map(t => (
                <div key={t.id} className="qr-cell" style={{ textAlign: 'center', border: '2px dashed #000', borderRadius: 12, padding: 10 }}>
                  <div style={{ fontSize: 18, fontWeight: 900, marginBottom: 4 }}>{isAr ? 'طاولة' : 'Table'} {t.name}{t.zone ? ` · ${t.zone}` : ''}</div>
                  <div style={{ display: 'flex', justifyContent: 'center' }}>
                    <QRCodeCanvas value={`${window.location.origin}/r/${user?.tenant_id}/${t.id}`} size={150} />
                  </div>
                  <div style={{ fontSize: 12, fontWeight: 700, marginTop: 4 }}>{isAr ? 'امسح واطلب من طاولتك' : 'Scannez et commandez'}</div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </Layout>
  );
}
