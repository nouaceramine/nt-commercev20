import { errText } from '../lib/errorText';
import { useState, useEffect } from 'react';
import { useSearchParams } from 'react-router-dom';
import apiClient from '../lib/apiClient';
import { useLanguage } from '../contexts/LanguageContext';
import { useAuth } from '../contexts/AuthContext';
import { Layout } from '../components/Layout';
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '../components/ui/card';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { Badge } from '../components/ui/badge';
import { Textarea } from '../components/ui/textarea';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '../components/ui/tabs';
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from '../components/ui/dialog';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '../components/ui/table';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '../components/ui/alert-dialog';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../components/ui/select';
import { toast } from 'sonner';
import { 
  Clock, 
  Play,
  StopCircle,
  TrendingUp,
  TrendingDown,
  Calendar,
  FileText,
  Banknote,
  History,
  Lock,
  Users,
  BarChart3,
  User,
  Mail,
  Send,
  RefreshCw, Printer, Download, Layers
} from 'lucide-react';

export default function DailySessionsPage() {
  const { t, language } = useLanguage();
  const { user } = useAuth();
  const isAdmin = user?.role === 'admin' || user?.role === 'super_admin';
  
  const [sessions, setSessions] = useState([]);
  const [allSessions, setAllSessions] = useState([]);
  const [currentSession, setCurrentSession] = useState(null);
  const [todaySales, setTodaySales] = useState([]);
  const [_cashBoxes, setCashBoxes] = useState([]);
  const [loading, setLoading] = useState(true);
  const [summary, setSummary] = useState(null);
  const [summaryDays, setSummaryDays] = useState('7');
  const [sumFrom, setSumFrom] = useState('');
  const [sumTo, setSumTo] = useState('');
  const [sumFromInput, setSumFromInput] = useState('');
  const [sumToInput, setSumToInput] = useState('');
  const [liveCur, setLiveCur] = useState(null);
  const [detQuery, setDetQuery] = useState('');
  const [detPmFilter, setDetPmFilter] = useState('all');

  const [searchParams] = useSearchParams();
  const initialTab = searchParams.get('tab') === 'all-sessions' ? 'all-sessions' : 'my-sessions';
  const [activeTab, setActiveTab] = useState(initialTab);
  const initialStatus = ['all', 'open', 'closed'].includes(searchParams.get('status')) ? searchParams.get('status') : 'all';
  const [statusFilter, setStatusFilter] = useState(initialStatus);
  const [sessionSearch, setSessionSearch] = useState('');
  const [sessionFull, setSessionFull] = useState(null);
  const [sessionFullLoading, setSessionFullLoading] = useState(false);
  const [sessionCode, setSessionCode] = useState('');  // كود الحصة
  
  // Dialogs
  const [showStartDialog, setShowStartDialog] = useState(false);
  const [showCloseDialog, setShowCloseDialog] = useState(false);
  const [showDetailsDialog, setShowDetailsDialog] = useState(false);
  const [showClosingReport, setShowClosingReport] = useState(false);
  const [closingReport, setClosingReport] = useState(null);
  const [selectedSession, setSelectedSession] = useState(null);
  const [reportEmail, setReportEmail] = useState('');
  const [sendingEmail, setSendingEmail] = useState(false);
  
  // Form
  const [openingCash, setOpeningCash] = useState(0);
  const [closingNotes, setClosingNotes] = useState('');
  const [actualCash, setActualCash] = useState(0);
  const [transferToSafe, setTransferToSafe] = useState(true);  // p291: تحويل الحصيلة للخزنة تلقائياً

  useEffect(() => {
    fetchData();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Fetch session code when dialog opens
  useEffect(() => {
    if (showStartDialog && !sessionCode) {
      apiClient.get(`/daily-sessions/generate-code`)
        .then(res => setSessionCode(res.data.code))
        .catch(() => {});
    }
  }, [showStartDialog]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (isAdmin && activeTab === 'reports') {
      fetchSummary();
    }
    if (isAdmin && activeTab === 'all-sessions') {
      fetchAllSessions();
    }
  }, [summaryDays, sumFrom, sumTo, activeTab, isAdmin]); // eslint-disable-line react-hooks/exhaustive-deps

  const fetchAllSessions = async () => {
    try {
      const response = await apiClient.get(`/daily-sessions?all_users=true`);
      setAllSessions(response.data);
    } catch (error) {
      console.error('Error fetching all sessions:', error);
    }
  };

  const fetchData = async () => {
    setLoading(true);
    try {
      const [sessionsRes, currentRes, salesRes, cashRes] = await Promise.all([
        apiClient.get(`/daily-sessions`).catch(() => ({ data: [] })),
        apiClient.get(`/daily-sessions/current`).catch(() => ({ data: null })),
        apiClient.get(`/sales`),
        apiClient.get(`/cash-boxes`)
      ]);
      
      setSessions(sessionsRes.data);
      setCashBoxes(cashRes.data);
      setCurrentSession(currentRes.data || null);
      if (currentRes.data?.id) {
        apiClient.get(`/daily-sessions/${currentRes.data.id}/full`).then(r => setLiveCur(r.data?.summary || null)).catch(() => {});
      } else {
        setLiveCur(null);
      }
      
      // P654: compare real local calendar days, not the UTC ISO prefix, and
      // never include returned/cancelled rows in the visible session totals.
      const dayKey = (value) => {
        const d = value instanceof Date ? value : new Date(value);
        return Number.isNaN(d.getTime()) ? '' : `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
      };
      const today = dayKey(new Date());
      const todaySalesData = salesRes.data.filter(s => dayKey(s.created_at) === today && !['returned', 'cancelled'].includes(s.status));
      setTodaySales(todaySalesData);
      
      // Set actual cash from cash box
      const cashBox = cashRes.data.find(b => b.id === 'cash');
      if (cashBox) {
        setActualCash(cashBox.balance || 0);
        if (!currentRes.data) {
          setOpeningCash(cashBox.balance || 0);
        }
      }
    } catch (error) {
      console.error('Error fetching data:', error);
    } finally {
      setLoading(false);
    }
  };

  const fetchSummary = async () => {
    try {
      const qs = (sumFrom && sumTo) ? `start_date=${sumFrom}&end_date=${sumTo}` : `days=${summaryDays}`;
      const response = await apiClient.get(`/daily-sessions/summary?${qs}`);
      setSummary(response.data);
    } catch (error) {
      console.error('Error fetching summary:', error);
      toast.error(errText(error) || 'تعذّر تحميل تقارير الحصص');
    }
  };

  const dzKeyOf = (d) => new Intl.DateTimeFormat('en-CA', { timeZone: 'Africa/Algiers' }).format(d);
  const setSumQuick = (kind) => {
    const now = new Date();
    const today = dzKeyOf(now);
    if (kind === 'days7') { setSummaryDays('7'); setSumFrom(''); setSumTo(''); }
    else if (kind === 'days30') { setSummaryDays('30'); setSumFrom(''); setSumTo(''); }
    else if (kind === 'today') { setSumFrom(today); setSumTo(today); }
    else if (kind === 'yesterday') { const y = dzKeyOf(new Date(now.getTime() - 86400000)); setSumFrom(y); setSumTo(y); }
    else if (kind === 'month') {
      const [yy, mm] = today.split('-');
      setSumFrom(`${yy}-${mm}-01`); setSumTo(today);
    }
  };
  const applySumCustom = () => {
    if (!sumFromInput || !sumToInput) { toast.error('حدّد تاريخ البداية والنهاية'); return; }
    if (sumFromInput > sumToInput) { toast.error('تاريخ البداية بعد النهاية'); return; }
    setSumFrom(sumFromInput); setSumTo(sumToInput);
  };

  const startSession = async () => {
    try {
      // Generate session code first
      let code = '';
      try {
        const codeRes = await apiClient.get(`/daily-sessions/generate-code`);
        code = codeRes.data.code;
      } catch (e) {
        console.error('Error generating session code:', e);
      }
      
      const session = {
        code: code,
        opening_cash: openingCash,
        opened_at: new Date().toISOString(),
        status: 'open'
      };
      
      const response = await apiClient.post(`/daily-sessions`, session);
      setCurrentSession(response.data);
      setShowStartDialog(false);
      setSessionCode('');
      toast.success(language === 'ar' ? 'تم فتح الحصة بنجاح' : 'Session ouverte avec succès');
      fetchData();
    } catch (error) {
      toast.error(errText(error) ||  t.somethingWentWrong);
    }
  };

  const closeSession = async () => {
    if (!currentSession) return;
    
    try {
      const closingData = {
        closing_cash: actualCash,
        closed_at: new Date().toISOString(),
        notes: closingNotes,
        status: 'closed',
        transfer_to_safe: transferToSafe  // p291
      };
      
      // p672: استخدم أرقام الخادم الفعلية من الحصة المغلقة وليس حسابات المتصفح على مبيعات اليوم كلها
      await apiClient.put(`/daily-sessions/${currentSession.id}/close`, closingData);
      let fullData = null;
      try { fullData = (await apiClient.get(`/daily-sessions/${currentSession.id}/full`)).data; } catch (_e) {}
      const summ = fullData?.summary || null;
      const sessDoc = fullData?.session || {};
      const cashSalesTotal = summ ? summ.bridge.cash_sales_in : todaySales.filter(s => s.payment_method === 'cash').reduce((sum, s) => sum + s.total, 0);
      const totalSales = summ ? summ.total_sales : todaySales.reduce((sum, s) => sum + s.total, 0);
      const creditSalesTotal = summ ? summ.credit_total : 0;
      const expectedCash = summ ? summ.expected_cash : ((currentSession.opening_cash || 0) + cashSalesTotal);

      const report = {
        sessionId: currentSession.id,
        code: sessDoc.code || currentSession.code || '',
        openedAt: currentSession.opened_at,
        closedAt: sessDoc.closed_at || new Date().toISOString(),
        openingCash: summ ? summ.opening_cash : (currentSession.opening_cash || 0),
        closingCash: actualCash,
        transferToSafe,
        expectedCash,
        cashDifference: summ?.difference != null ? summ.difference : (actualCash - expectedCash),
        salesCount: summ ? summ.sales_count : todaySales.length,
        totalSales,
        cashSales: cashSalesTotal,
        creditSales: creditSalesTotal,
        partialSales: 0,
        partialPaid: 0,
        totalCollected: summ ? summ.paid_total : cashSalesTotal,
        totalDebts: creditSalesTotal,
        estimatedProfit: summ ? summ.operating_profit : 0,
        notes: closingNotes,
        bridge: summ ? summ.bridge : null,
        operatingExpenses: summ ? summ.operating_expenses : 0,
        workerCashExpenses: summ ? summ.worker_cash_expenses : 0,
        purchasesPaid: summ ? summ.purchases_paid : 0,
        salesByPaymentType: summ
          ? summ.payment_methods.map(m => ({ type: m.key, label: pmLabel(m.key), count: m.count, total: m.total }))
          : [{ type: 'cash', label: pmLabel('cash'), count: todaySales.length, total: cashSalesTotal }],
        topCustomers: getTopCustomers(fullData?.sales || todaySales),
      };

      setCurrentSession(null);
      setClosingNotes('');
      fetchData();
    } catch (error) {
      toast.error(errText(error) ||  t.somethingWentWrong);
    }
  };

  // Get top customers from sales
  const getTopCustomers = (sales) => {
    const customerTotals = {};
    sales.forEach(sale => {
      if (sale.customer_name) {
        if (!customerTotals[sale.customer_name]) {
          customerTotals[sale.customer_name] = { name: sale.customer_name, total: 0, count: 0 };
        }
        customerTotals[sale.customer_name].total += sale.total;
        customerTotals[sale.customer_name].count += 1;
      }
    });
    return Object.values(customerTotals)
      .sort((a, b) => b.total - a.total)
      .slice(0, 5);
  };

  const viewSessionDetails = async (session) => {
    setSelectedSession(session);
    setSessionFull(null);
    setDetQuery(''); setDetPmFilter('all');
    setShowDetailsDialog(true);
    setSessionFullLoading(true);
    try {
      const r = await apiClient.get(`/daily-sessions/${session.id}/full`);
      setSessionFull(r.data);
      if (r.data?.session) setSelectedSession(r.data.session);
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setSessionFullLoading(false);
    }
  };

  const calculateSessionStats = (session) => {
    const isOpen = session.status !== 'closed';
    const salesTotal = isOpen && session.live_total_sales != null ? session.live_total_sales : Number(session.total_sales || 0);
    const cashSales = isOpen && session.live_cash_sales != null ? session.live_cash_sales : Number(session.cash_sales || 0);
    const creditSales = Number(session.credit_sales || 0);
    const expectedCash = session.expected_cash != null
      ? Number(session.expected_cash)
      : (Number(session.opening_cash || 0) + cashSales + Number(session.debt_collections || 0) - Number(session.debt_payouts || 0) - Number(session.cash_expenses || 0) - Number(session.cash_purchases || 0));
    const difference = !isOpen && session.closing_cash != null ? (Number(session.closing_cash) - expectedCash) : null;
    const uncountedClose = !isOpen && (session.uncounted_close != null ? !!session.uncounted_close : (Number(session.closing_cash || 0) === 0 && expectedCash > 1));
    return { salesTotal, cashSales, creditSales, expectedCash, difference, uncountedClose };
  };

  const renderDiffBadge = (session) => {
    const st = calculateSessionStats(session);
    if (session.status !== 'closed') return <Badge variant="outline" className="bg-emerald-50 text-emerald-700">مفتوحة</Badge>;
    if (st.uncountedClose) {
      return <Badge variant="outline" className="bg-amber-50 text-amber-800 border-amber-300 text-[10px]" title={`المتوقع ${st.expectedCash.toFixed(2)} دج — سُجّل عند الغلق 0`}>أُغلقت دون عدّ (0)</Badge>;
    }
    const d = st.difference || 0;
    return (
      <Badge className={Math.abs(d) < 0.5 ? 'bg-emerald-100 text-emerald-800' : d > 0 ? 'bg-blue-100 text-blue-800' : 'bg-red-100 text-red-800'}>
        {d > 0 ? '+' : ''}{d.toFixed(2)}
      </Badge>
    );
  };

  const pmLabel = (k) => {
    const key = String(k || '').toLowerCase();
    if (key === 'cash') return language === 'ar' ? 'نقدًا (كاش)' : 'Espèces';
    if (key === 'bank' || key === 'card') return language === 'ar' ? 'بطاقة / بنك' : 'Carte / Banque';
    if (key === 'credit' || key === 'debt') return language === 'ar' ? 'دين (آجل)' : 'Crédit';
    if (key === 'partial') return language === 'ar' ? 'دفع جزئي' : 'Partiel';
    return k || '—';
  };

  const money = (n) => (Number(n) || 0).toLocaleString('fr-DZ', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const fmtClock = (dtStr) => dtStr ? new Intl.DateTimeFormat('ar-DZ-u-nu-latn', { hour: '2-digit', minute: '2-digit', second: '2-digit', timeZone: 'Africa/Algiers', hour12: false }).format(new Date(dtStr)) : '—';
  const humanDuration = (mins) => {
    const m = Number(mins || 0);
    const h = Math.floor(m / 60); const r = m % 60;
    if (!m) return '—';
    return h ? `${h} س و ${r} د` : `${r} د`;
  };

  const openCloseDialog = () => {
    const exp = liveCur?.expected_cash != null ? Number(liveCur.expected_cash) : Number(currentSession?.opening_cash || 0) + Number(currentStats?.cashSales || 0);
    setActualCash(Math.round(exp * 100) / 100);
    setShowCloseDialog(true);
  };

  const currentStats = currentSession ? {
    totalSales: liveCur ? liveCur.total_sales : todaySales.reduce((sum, s) => sum + s.total, 0),
    cashSales: liveCur ? liveCur.bridge.cash_sales_in : todaySales.filter(s => s.payment_method === 'cash').reduce((sum, s) => sum + s.total, 0),
    creditSales: liveCur ? liveCur.credit_total : todaySales.filter(s => s.payment_type === 'credit').reduce((sum, s) => sum + (s.remaining || 0), 0),
    salesCount: liveCur ? liveCur.sales_count : todaySales.length,
    expectedCash: liveCur ? liveCur.expected_cash : (currentSession.opening_cash || 0) + todaySales.filter(s => s.payment_method === 'cash').reduce((sum, s) => sum + s.total, 0),
  } : null;

  const printSessionStatement = () => {
    const S = sessionFull?.summary;
    const sess = selectedSession || {};
    if (!S) { toast.error('انتظر اكتمال تحميل التقرير'); return; }
    const invRows = (sessionFull?.sales || []).map(sl => `<tr><td>${sl.invoice_number || sl.code || sl.id}</td><td>${fmtClock(sl.created_at)}</td><td>${sl.customer_name || ''}</td><td>${pmLabel(sl.payment_method)}</td><td>${money(sl.total)}</td><td>${money(sl.paid_amount)}</td></tr>`).join('');
    const b = S.bridge || {};
    const html = `<html dir="rtl"><head><meta charset="utf-8"><title>كشف الحصة ${sess.code || ''}</title>
      <style>body{font-family:Arial,sans-serif;padding:18px;color:#111}h2{margin:0 0 6px}h3{margin:14px 0 6px}table{width:100%;border-collapse:collapse;font-size:12px;margin-bottom:10px}th,td{border:1px solid #ccc;padding:5px;text-align:center}th{background:#f3f4f6}.sum{display:flex;gap:8px;flex-wrap:wrap}.box{flex:1;min-width:130px;border:1px solid #ccc;border-radius:6px;padding:8px;text-align:center}</style></head><body>
      <h2>كشف تفصيلي للحصة ${sess.code || ''} — ${sess.user_name || sess.created_by || ''}</h2>
      <p>الحالة: ${S.status === 'open' ? 'مفتوحة' : 'مغلقة'} | الفتح: ${formatDate(sess.opened_at)} | الإغلاق: ${sess.closed_at ? formatDate(sess.closed_at) : '—'} | المدة: ${humanDuration(S.duration_minutes)}</p>
      <div class="sum">
        <div class="box">رصيد الافتتاح<br><b>${money(S.opening_cash)}</b></div>
        <div class="box">المتوقع في الصندوق<br><b>${money(S.expected_cash)}</b></div>
        <div class="box">المبلغ المعدود<br><b>${S.closing_cash != null ? money(S.closing_cash) : '—'}</b></div>
        <div class="box">إجمالي المبيعات (${S.sales_count})<br><b>${money(S.total_sales)}</b></div>
      </div>
      <h3>جسر حركة الصندوق النقدية</h3>
      <table><tbody>
        <tr><td>+ مقبوضات نقدية من المبيعات</td><td>${money(b.cash_sales_in)}</td></tr>
        <tr><td>− مرتجعات وحذف فواتير مدفوعة من الصندوق</td><td>${money(b.sale_refunds_out)}</td></tr>
        <tr><td>− مصاريف وسلف نقدية خرجت من الصندوق</td><td>${money(b.cash_expenses_out)}</td></tr>
        <tr><td>− مشتريات صافية مدفوعة من الصندوق</td><td>${money(b.cash_purchases_net_out)}</td></tr>
        <tr><td>+ تحصيلات ديون صافية</td><td>${money(b.debt_collections_net_in)}</td></tr>
      </tbody></table>
      <h3>الفواتير (${S.sales_count})</h3>
      <table><thead><tr><th>الفاتورة</th><th>الوقت</th><th>الزبون</th><th>الدفع</th><th>الإجمالي</th><th>المدفوع</th></tr></thead><tbody>${invRows}</tbody></table>
      <script>window.onload=()=>window.print();</script></body></html>`;
    const w = window.open('', '_blank', 'width=900,height=950');
    if (w) { w.document.open(); w.document.write(html); w.document.close(); }
  };

  const exportSessionCsv = () => {
    const rows = filteredDetSales;
    const head = ['الفاتورة', 'الوقت', 'الزبون', 'طريقة الدفع', 'الإجمالي', 'المدفوع', 'المتبقي'];
    const lines = [head.join(',')].concat(rows.map(sl => [
      `"${sl.invoice_number || sl.code || sl.id || ''}"`,
      `"${sl.created_at || ''}"`,
      `"${String(sl.customer_name || '').replace(/"/g, '""')}"`,
      `"${pmLabel(sl.payment_method)}"`,
      Number(sl.total || 0).toFixed(2), Number(sl.paid_amount || 0).toFixed(2), Number(sl.remaining || 0).toFixed(2),
    ].join(',')));
    const blob = new Blob(['\uFEFF' + lines.join('\n')], { type: 'text/csv;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `session_${selectedSession?.code || selectedSession?.id || 'report'}.csv`;
    a.click();
  };

  const visibleAllSessions = allSessions.filter(session => {
    if (statusFilter !== 'all' && session.status !== statusFilter) return false;
    const q = sessionSearch.trim().toLowerCase();
    if (!q) return true;
    return [session.code, session.user_name, session.created_by, session.notes, session.opened_at, session.closed_at]
      .some(v => String(v || '').toLowerCase().includes(q));
  });
  const openCount = allSessions.filter(x => x.status === 'open').length;
  const closedCount = allSessions.filter(x => x.status === 'closed').length;
  const filteredDetSales = (sessionFull?.sales || []).filter(sl => {
    if (detPmFilter !== 'all' && String(sl.payment_method || sl.payment_type || 'cash') !== detPmFilter) return false;
    if (detQuery.trim()) {
      const q = detQuery.trim().toLowerCase();
      const hay = `${sl.invoice_number || ''} ${sl.code || ''} ${sl.customer_name || ''} ${(sl.items || []).map(i => i.product_name || '').join(' ')}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const formatDate = (dateString) => {
    if (!dateString) return '—';
    try {
      return new Intl.DateTimeFormat(language === 'ar' ? 'ar-DZ-u-nu-latn' : 'fr-FR', {
        year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
        timeZone: 'Africa/Algiers', hour12: false,
      }).format(new Date(dateString));
    } catch (_e) { return String(dateString); }
  };

  const formatTime = (dateString) => {
    if (!dateString) return '—';
    return new Intl.DateTimeFormat(language === 'ar' ? 'ar-DZ-u-nu-latn' : 'fr-FR', {
      hour: '2-digit', minute: '2-digit', timeZone: 'Africa/Algiers', hour12: false,
    }).format(new Date(dateString));
  };

  if (loading) {
    return <Layout><div className="flex items-center justify-center min-h-[60vh]"><div className="spinner" /></div></Layout>;
  }

  return (
    <Layout>
      <div className="space-y-6 animate-fade-in" data-testid="daily-sessions-page">
        {/* Header */}
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h1 className="text-3xl font-bold tracking-tight">
              {language === 'ar' ? 'حصص البيع اليومية' : 'Sessions de vente'}
            </h1>
            <p className="text-muted-foreground mt-1">
              {language === 'ar' ? 'تتبع الصندوق النقدي والمبيعات اليومية' : 'Suivi de la caisse et des ventes quotidiennes'}
            </p>
          </div>
          {!currentSession ? (
            <Button onClick={() => setShowStartDialog(true)} className="gap-2 bg-emerald-600 hover:bg-emerald-700" data-testid="open-session-btn">
              <Play className="h-4 w-4" />
              {language === 'ar' ? 'فتح حصة جديدة' : 'Ouvrir une session'}
            </Button>
          ) : (
            <Button onClick={openCloseDialog} variant="destructive" className="gap-2" data-testid="close-session-btn">
              <StopCircle className="h-4 w-4" />
              {language === 'ar' ? 'غلق الحصة' : 'Fermer la session'}
            </Button>
          )}
        </div>

        {/* Tabs for Admin */}
        {isAdmin ? (
          <Tabs value={activeTab} onValueChange={setActiveTab}>
            <TabsList className="grid w-full max-w-md grid-cols-3">
              <TabsTrigger value="my-sessions" className="gap-2">
                <User className="h-4 w-4" />
                {language === 'ar' ? 'حصصي' : 'Mes sessions'}
              </TabsTrigger>
              <TabsTrigger value="all-sessions" className="gap-2">
                <Users className="h-4 w-4" />
                {language === 'ar' ? 'الكل' : 'Toutes'}
              </TabsTrigger>
              <TabsTrigger value="reports" className="gap-2">
                <BarChart3 className="h-4 w-4" />
                {language === 'ar' ? 'التقارير' : 'Rapports'}
              </TabsTrigger>
            </TabsList>

            {/* My Sessions Tab */}
            <TabsContent value="my-sessions" className="space-y-6">
              {renderCurrentSession()}
              <div className="flex flex-wrap gap-2 items-center">
                <Button variant={statusFilter === 'all' ? 'default' : 'outline'} size="sm" onClick={() => setStatusFilter('all')}>{language === 'ar' ? 'كل حصصي (مفتوحة + مغلقة)' : 'Toutes'}</Button>
                <Button variant={statusFilter === 'closed' ? 'default' : 'outline'} size="sm" onClick={() => setStatusFilter('closed')}>{language === 'ar' ? 'المغلقة فقط' : 'Fermées'}</Button>
                <Button variant={statusFilter === 'open' ? 'default' : 'outline'} size="sm" onClick={() => setStatusFilter('open')}>{language === 'ar' ? 'المفتوحة فقط' : 'Ouvertes'}</Button>
              </div>
              {renderSessionsHistory(sessions.filter(s => (statusFilter === 'all' || s.status === statusFilter) && (!sessionSearch || JSON.stringify(s).toLowerCase().includes(sessionSearch.toLowerCase()))))}
              <Input value={sessionSearch} onChange={e => setSessionSearch(e.target.value)} placeholder={language === 'ar' ? 'بحث بالكود أو المستخدم أو الملاحظة…' : 'Rechercher…'} className="max-w-md" data-testid="my-sessions-search" />
            </TabsContent>

            {/* All Sessions Tab */}
            <TabsContent value="all-sessions" className="space-y-6">
              {renderAllSessionsTable()}
            </TabsContent>

            {/* Reports Tab */}
            <TabsContent value="reports" className="space-y-6">
              {renderReports()}
            </TabsContent>
          </Tabs>
        ) : (
          <div className="space-y-6">
            {renderCurrentSession()}
            <div className="flex flex-wrap gap-2">
              {[['all', 'كل الحصص المفتوحة والمغلقة'], ['closed', 'المغلقة'], ['open', 'المفتوحة']].map(([k, label]) => (
                <Button key={k} variant={statusFilter === k ? 'default' : 'outline'} size="sm" onClick={() => setStatusFilter(k)}>{label}</Button>
              ))}
            </div>
            {renderSessionsHistory(sessions.filter(s => statusFilter === 'all' || s.status === statusFilter))}
          </div>
        )}

        {/* Dialogs */}
        {renderStartDialog()}
        {renderCloseDialog()}
        {renderDetailsDialog()}
        {renderClosingReportDialog()}
      </div>
    </Layout>
  );

  // Render functions
  function renderCurrentSession() {
    return currentSession ? (
      <Card className="bg-gradient-to-br from-emerald-50 to-emerald-100 border-emerald-200">
        <CardHeader>
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-3">
              <div className="p-3 rounded-xl bg-emerald-500 text-white">
                <Clock className="h-6 w-6" />
              </div>
              <div>
                <CardTitle className="text-emerald-800">
                  {language === 'ar' ? 'حصتك الحالية' : 'Votre session en cours'}
                </CardTitle>
                <CardDescription>
                  {language === 'ar' ? 'بدأت في' : 'Ouverte à'}: {formatTime(currentSession.opened_at)}
                </CardDescription>
              </div>
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              <Button size="sm" variant="outline" onClick={() => viewSessionDetails(currentSession)} data-testid="current-session-details-btn">
                <FileText className="h-4 w-4 ml-1" />{language === 'ar' ? 'تفاصيل الحصة الحية' : 'Détails'}
              </Button>
              <Badge className="bg-emerald-500 text-white text-lg px-4 py-1">
                {language === 'ar' ? 'مفتوحة' : 'Ouverte'}
              </Badge>
            </div>
          </div>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
            <div className="p-4 bg-white/60 rounded-xl">
              <p className="text-sm text-muted-foreground">{language === 'ar' ? 'رصيد الافتتاح' : 'Ouverture'}</p>
              <p className="text-2xl font-bold text-emerald-700">{currentSession.opening_cash?.toFixed(2)}</p>
              <p className="text-xs text-muted-foreground">{t.currency}</p>
            </div>
            <div className="p-4 bg-white/60 rounded-xl">
              <p className="text-sm text-muted-foreground">{language === 'ar' ? 'المبيعات النقدية' : 'Ventes espèces'}</p>
              <p className="text-2xl font-bold text-blue-600">{currentStats?.cashSales.toFixed(2)}</p>
              <p className="text-xs text-muted-foreground">{t.currency}</p>
            </div>
            <div className="p-4 bg-white/60 rounded-xl">
              <p className="text-sm text-muted-foreground">{language === 'ar' ? 'البيع بالدين' : 'Ventes crédit'}</p>
              <p className="text-2xl font-bold text-amber-600">{currentStats?.creditSales.toFixed(2)}</p>
              <p className="text-xs text-muted-foreground">{t.currency}</p>
            </div>
            <div className="p-4 bg-white/60 rounded-xl">
              <p className="text-sm text-muted-foreground">{language === 'ar' ? 'عدد المبيعات' : 'Nb ventes'}</p>
              <p className="text-2xl font-bold">{currentStats?.salesCount}</p>
              <p className="text-xs text-muted-foreground">{language === 'ar' ? 'عملية' : 'ventes'}</p>
            </div>
            <div className="p-4 bg-white/60 rounded-xl border-2 border-emerald-300">
              <p className="text-sm text-muted-foreground">{language === 'ar' ? 'المتوقع في الصندوق' : 'Attendu caisse'}</p>
              <p className="text-2xl font-bold text-emerald-700">{currentStats?.expectedCash.toFixed(2)}</p>
              <p className="text-xs text-muted-foreground">{t.currency}</p>
            </div>
          </div>
        </CardContent>
      </Card>
    ) : (
      <Card className="bg-muted/30 border-dashed">
        <CardContent className="p-8 text-center">
          <Lock className="h-12 w-12 mx-auto mb-4 text-muted-foreground" />
          <h3 className="text-lg font-semibold mb-2">
            {language === 'ar' ? 'لا توجد حصة مفتوحة' : 'Aucune session ouverte'}
          </h3>
          <p className="text-muted-foreground mb-4">
            {language === 'ar' ? 'افتح حصة جديدة لبدء تتبع المبيعات' : 'Ouvrez une session pour commencer le suivi'}
          </p>
          <Button onClick={() => setShowStartDialog(true)} className="gap-2">
            <Play className="h-4 w-4" />
            {language === 'ar' ? 'فتح حصة' : 'Ouvrir session'}
          </Button>
        </CardContent>
      </Card>
    );
  }

  function renderSessionsHistory(filteredSessions) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <History className="h-5 w-5" />
            {language === 'ar' ? 'سجل حصصك' : 'Historique de vos sessions'}
          </CardTitle>
        </CardHeader>
        <CardContent>
          {filteredSessions.length === 0 ? (
            <div className="text-center py-8 text-muted-foreground">
              <Calendar className="h-12 w-12 mx-auto mb-4 opacity-50" />
              <p>{language === 'ar' ? 'لا يوجد سجل حصص سابقة' : 'Aucun historique'}</p>
            </div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{language === 'ar' ? 'التاريخ' : 'Date'}</TableHead>
                  <TableHead>{language === 'ar' ? 'الافتتاح' : 'Ouverture'}</TableHead>
                  <TableHead>{language === 'ar' ? 'الإغلاق' : 'Fermeture'}</TableHead>
                  <TableHead>{language === 'ar' ? 'المبيعات' : 'Ventes'}</TableHead>
                  <TableHead>{language === 'ar' ? 'الفرق' : 'Différence'}</TableHead>
                  <TableHead></TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filteredSessions.map(session => {
                  const stats = calculateSessionStats(session);
                  return (
                    <TableRow key={session.id}>
                      <TableCell className="font-medium">{formatDate(session.opened_at)}</TableCell>
                      <TableCell>{session.opening_cash?.toFixed(2)} {t.currency}</TableCell>
                      <TableCell>{session.closing_cash != null ? Number(session.closing_cash).toFixed(2) : '—'} {session.closing_cash != null ? t.currency : ''}</TableCell>
                      <TableCell className="text-emerald-600 font-semibold">
                        {stats.salesTotal.toFixed(2)} {t.currency}
                      </TableCell>
                      <TableCell>{renderDiffBadge(session)}</TableCell>
                      <TableCell>
                        <Button variant="ghost" size="sm" onClick={() => viewSessionDetails(session)}>
                          <FileText className="h-4 w-4" />
                        </Button>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    );
  }

  function renderAllSessionsTable() {
    return (
      <Card>
        <CardHeader className="space-y-3">
          <CardTitle className="flex items-center gap-2 flex-wrap">
            <Users className="h-5 w-5" />
            {language === 'ar' ? 'كل حصص العمل — المفتوحة والمغلقة' : 'Toutes les sessions'}
            <Badge variant="secondary">{allSessions.length}</Badge>
            <Badge className="bg-emerald-600 text-white">{openCount} {language === 'ar' ? 'مفتوحة' : 'ouverte(s)'}</Badge>
            <Badge variant="outline">{closedCount} {language === 'ar' ? 'مغلقة' : 'fermée(s)'}</Badge>
          </CardTitle>
          <div className="flex flex-wrap gap-2 items-center">
            {[['all', 'الكل'], ['closed', 'المغلقة'], ['open', 'المفتوحة']].map(([key, label]) => (
              <Button key={key} size="sm" variant={statusFilter === key ? 'default' : 'outline'}
                onClick={() => setStatusFilter(key)} data-testid={`sessions-status-${key}`}>{label}</Button>
            ))}
            <Input value={sessionSearch} onChange={e => setSessionSearch(e.target.value)}
              placeholder={language === 'ar' ? 'بحث بالكود، الموظف، التاريخ أو الملاحظة…' : 'Rechercher…'}
              className="max-w-md" data-testid="sessions-search" />
            <Button variant="ghost" size="sm" onClick={fetchAllSessions}><RefreshCw className="h-4 w-4" /></Button>
          </div>
        </CardHeader>
        <CardContent>
          {visibleAllSessions.length === 0 ? (
            <div className="text-center py-8 text-muted-foreground">{language === 'ar' ? 'لا توجد حصص مطابقة' : 'Aucune session'}</div>
          ) : (
            <div className="overflow-x-auto">
              <Table>
                <TableHeader><TableRow>
                  <TableHead>الكود</TableHead><TableHead>الموظف</TableHead><TableHead>الحالة</TableHead>
                  <TableHead>الفتح</TableHead><TableHead>الإغلاق</TableHead>
                  <TableHead>رصيد الافتتاح</TableHead><TableHead>المبيعات</TableHead><TableHead>النقدية</TableHead><TableHead>الدين</TableHead>
                  <TableHead>رصيد الإغلاق</TableHead><TableHead>المحوّل للخزنة</TableHead><TableHead>الفرق</TableHead><TableHead>تفاصيل</TableHead>
                </TableRow></TableHeader>
                <TableBody>
                  {visibleAllSessions.map(session => {
                    const stats = calculateSessionStats(session);
                    return (
                      <TableRow key={session.id} data-testid={`session-row-${session.id}`}>
                        <TableCell className="font-mono" dir="ltr">{session.code || '-'}</TableCell>
                        <TableCell className="font-medium whitespace-nowrap">{session.user_name || session.created_by || '-'}</TableCell>
                        <TableCell><Badge className={session.status === 'open' ? 'bg-emerald-600 text-white' : 'bg-gray-100 text-gray-700'}>{session.status === 'open' ? 'مفتوحة' : 'مغلقة'}</Badge></TableCell>
                        <TableCell className="whitespace-nowrap" dir="ltr">{formatDate(session.opened_at)}</TableCell>
                        <TableCell className="whitespace-nowrap" dir="ltr">{session.closed_at ? formatDate(session.closed_at) : '—'}</TableCell>
                        <TableCell>{Number(session.opening_cash || 0).toFixed(2)}</TableCell>
                        <TableCell className="text-emerald-700 font-bold">{stats.salesTotal.toFixed(2)}</TableCell>
                        <TableCell>{stats.cashSales.toFixed(2)}</TableCell>
                        <TableCell>{Number(session.credit_sales || 0).toFixed(2)}</TableCell>
                        <TableCell>{session.closing_cash != null ? Number(session.closing_cash).toFixed(2) : '—'}</TableCell>
                        <TableCell>{Number(session.cash_transferred_to_safe || 0).toFixed(2)}</TableCell>
                        <TableCell>{renderDiffBadge(session)}</TableCell>
                        <TableCell><Button variant="outline" size="sm" onClick={() => viewSessionDetails(session)} data-testid={`session-details-${session.id}`}><FileText className="h-4 w-4 ml-1" />كل المعطيات</Button></TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </div>
          )}
        </CardContent>
      </Card>
    );
  }

  function renderReports() {
    const o = summary?.overall || {};
    const sumPresetActive = (k) => {
      if (k === 'days7') return !sumFrom && !sumTo && summaryDays === '7';
      if (k === 'days30') return !sumFrom && !sumTo && summaryDays === '30';
      if (k === 'today') return sumFrom && sumFrom === sumTo && sumFrom === dzKeyOf(new Date());
      if (k === 'month') return sumFrom && sumFrom.endsWith('-01') && sumFrom.slice(0, 7) === dzKeyOf(new Date()).slice(0, 7);
      return false;
    };
    return (
      <div className="space-y-5" data-testid="sessions-reports-tab">
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-base font-bold flex items-center gap-2"><Calendar className="h-4 w-4" />الفترة الزمنية للتقرير</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="flex items-center gap-2 flex-wrap">
              {[['today', 'اليوم'], ['yesterday', 'الأمس'], ['days7', 'آخر 7 أيام'], ['days30', 'آخر 30 يومًا'], ['month', 'هذا الشهر']].map(([k, lbl]) => (
                <Button key={k} size="sm" variant={sumPresetActive(k) ? 'default' : 'outline'} onClick={() => setSumQuick(k)} data-testid={`sum-preset-${k}`}>{lbl}</Button>
              ))}
            </div>
            <div className="flex items-end gap-2 flex-wrap bg-muted/30 rounded-lg p-2.5">
              <div className="space-y-1"><Label className="text-xs">من تاريخ</Label><Input type="date" value={sumFromInput} onChange={e => setSumFromInput(e.target.value)} className="h-9 w-40" data-testid="sum-from-input" /></div>
              <div className="space-y-1"><Label className="text-xs">إلى تاريخ</Label><Input type="date" value={sumToInput} onChange={e => setSumToInput(e.target.value)} className="h-9 w-40" data-testid="sum-to-input" /></div>
              <Button size="sm" className="h-9" onClick={applySumCustom} data-testid="sum-apply-btn">تطبيق المدة</Button>
              <span className="text-xs font-bold text-muted-foreground ms-auto" data-testid="sum-period-label">{summary?.period_label || `آخر ${summaryDays} يوم`}</span>
            </div>
          </CardContent>
        </Card>

        {!summary ? (
          <div className="text-center py-10 text-muted-foreground">… جارٍ تحميل التقرير</div>
        ) : (
          <>
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
              <Card><CardContent className="p-4 text-center" data-testid="sessions-sum-total">
                <p className="text-xs text-muted-foreground">عدد الحصص في الفترة</p>
                <p className="text-2xl font-black mt-1">{o.total_sessions || 0}</p>
                <p className="text-[11px] text-muted-foreground mt-1">المغلقة {o.closed_count || 0} · المفتوحة {o.open_count || 0}</p>
              </CardContent></Card>
              <Card><CardContent className="p-4 text-center" data-testid="sessions-sum-sales">
                <p className="text-xs text-muted-foreground">إجمالي المبيعات (مفتوحة + مغلقة)</p>
                <p className="text-xl font-black text-emerald-700 mt-1">{money(o.total_sales)}</p>
                <p className="text-[11px] text-muted-foreground mt-1">المغلقة وحدها: {money(o.closed_sales)}</p>
              </CardContent></Card>
              <Card><CardContent className="p-4 text-center">
                <p className="text-xs text-muted-foreground">المقبوض نقدًا بالصندوق (للمغلقة)</p>
                <p className="text-xl font-black text-blue-700 mt-1">{money(o.total_cash_sales)}</p>
                <p className="text-[11px] text-muted-foreground mt-1">دين جديد: {money(o.total_credit_sales)}</p>
              </CardContent></Card>
              <Card className="border-primary/30"><CardContent className="p-4 text-center" data-testid="sessions-sum-counted-diff">
                <p className="text-xs font-bold text-muted-foreground">فروق الصندوق للحصص المعدودة فقط</p>
                <p className={`text-xl font-black mt-1 ${(o.counted_difference || 0) >= 0 ? 'text-emerald-700' : 'text-red-700'}`}>{(o.counted_difference || 0) > 0 ? '+' : ''}{money(o.counted_difference)}</p>
                <p className="text-[10px] text-muted-foreground mt-1">تستثني الحصص المغلقة دون عدّ</p>
              </CardContent></Card>
            </div>

            {(o.uncounted_count || 0) > 0 && (
              <div className="rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900 leading-relaxed" data-testid="sum-uncounted-note">
                تنبيه مفهومية: <b>{o.uncounted_count} حصة</b> أُغلقت بينما خانة «المبلغ الفعلي المعدود» سُجّلت فيها بـ <b>0 دج</b> رغم وجود مبيعات/نقد متوقع.
                لذلك أظهرناها كـ«أُغلقت دون عدّ (0)» ولم نحسب فرقها كعجز حقيقي. عند الغلق من شاشة POS أو من هنا يُقترح الآن المبلغ المتوقع تلقائيًا — عدّ الصندوق وأدخل الرقم الحقيقي.
              </div>
            )}

            <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
              <Card><CardContent className="p-3 text-center"><p className="text-xs text-muted-foreground">مصاريف التشغيل (غير أجور العمال)</p><p className="font-black text-base mt-1">{money(o.total_operating_expenses)} دج</p></CardContent></Card>
              <Card><CardContent className="p-3 text-center"><p className="text-xs text-muted-foreground">سحوبات ورواتب العمال النقدية</p><p className="font-black text-base mt-1 text-orange-700">{money(o.total_worker_cash_expenses)} دج</p></CardContent></Card>
              <Card><CardContent className="p-3 text-center"><p className="text-xs text-muted-foreground">المشتريات المدفوعة (للمخزون)</p><p className="font-black text-base mt-1">{money(o.total_purchases_paid)} دج</p></CardContent></Card>
              <Card><CardContent className="p-3 text-center"><p className="text-xs text-muted-foreground">الربح التشغيلي التقريبي (للمغلقة)</p><p className={`font-black text-base mt-1 ${(o.total_operating_profit || 0) >= 0 ? 'text-emerald-700' : 'text-red-600'}`}>{money(o.total_operating_profit)} دج</p></CardContent></Card>
            </div>

            {/* Per-session table */}
            <Card data-testid="sessions-period-card">
              <CardHeader><CardTitle className="flex items-center gap-2 text-base"><History className="h-5 w-5" />تفاصيل كل حصة في الفترة ({summary.sessions?.length || 0})</CardTitle></CardHeader>
              <CardContent>
                {!summary.sessions?.length ? (
                  <p className="text-center text-muted-foreground py-6 text-sm">لا توجد حصص في هذه الفترة</p>
                ) : (
                  <div className="overflow-x-auto">
                    <Table>
                      <TableHeader><TableRow className="text-xs">
                        <TableHead>الكود</TableHead><TableHead>الموظف</TableHead><TableHead>الفتح → الإغلاق</TableHead><TableHead>المبيعات</TableHead>
                        <TableHead>المتوقع بالصندوق</TableHead><TableHead>العدّ الفعلي</TableHead><TableHead>الفرق / الحالة</TableHead><TableHead></TableHead>
                      </TableRow></TableHeader>
                      <TableBody>
                        {summary.sessions.map(r => (
                          <TableRow key={r.id} data-testid={`sum-row-${r.id}`} className="text-xs">
                            <TableCell className="font-mono font-bold" dir="ltr">{r.code || '—'}</TableCell>
                            <TableCell className="whitespace-nowrap font-medium">{r.user_name}</TableCell>
                            <TableCell className="whitespace-nowrap text-[11px]" dir="ltr">{formatDate(r.opened_at)} → {r.closed_at ? formatTime(r.closed_at) : 'الآن'}</TableCell>
                            <TableCell className="font-bold text-emerald-700">{money(r.total_sales)}</TableCell>
                            <TableCell>{money(r.expected_cash)}</TableCell>
                            <TableCell>{r.closing_cash != null ? money(r.closing_cash) : '—'}</TableCell>
                            <TableCell>
                              {r.status !== 'closed'
                                ? <Badge variant="outline" className="bg-emerald-50 text-emerald-700">مفتوحة</Badge>
                                : r.uncounted_close
                                  ? <Badge variant="outline" className="bg-amber-50 text-amber-800 border-amber-300">أُغلقت دون عدّ</Badge>
                                  : <Badge className={Math.abs(r.difference || 0) < 0.5 ? 'bg-emerald-100 text-emerald-800' : (r.difference || 0) > 0 ? 'bg-blue-100 text-blue-800' : 'bg-red-100 text-red-800'}>{(r.difference || 0) > 0 ? '+' : ''}{money(r.difference)}</Badge>}
                            </TableCell>
                            <TableCell><Button size="sm" variant="outline" className="h-8 text-xs" onClick={() => viewSessionDetails({ id: r.id })} data-testid={`summary-details-${r.id}`}>تفاصيل</Button></TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </div>
                )}
              </CardContent>
            </Card>

            {/* Per Employee Summary */}
            <Card>
              <CardHeader><CardTitle className="flex items-center gap-2 text-base"><Users className="h-5 w-5" />مجموع كل موظف في الفترة</CardTitle></CardHeader>
              <CardContent>
                {summary.by_user.length === 0 ? (
                  <div className="text-center py-6 text-muted-foreground text-sm">لا توجد بيانات</div>
                ) : (
                  <div className="overflow-x-auto">
                    <Table>
                      <TableHeader><TableRow className="text-xs">
                        <TableHead>الموظف</TableHead><TableHead>الحصص</TableHead><TableHead>المبيعات</TableHead><TableHead>النقدية</TableHead><TableHead>الدين</TableHead><TableHead>المصاريف الكلية</TableHead><TableHead>الفرق المعدود</TableHead>
                      </TableRow></TableHeader>
                      <TableBody>
                        {summary.by_user.map(uStat => (
                          <TableRow key={uStat.user_id} className="text-xs">
                            <TableCell className="font-medium">{uStat.user_name}</TableCell>
                            <TableCell>{uStat.sessions_count}{uStat.open_count ? ` (${uStat.open_count} مفتوحة)` : ''}</TableCell>
                            <TableCell className="text-emerald-600 font-semibold">{money(uStat.total_sales)}</TableCell>
                            <TableCell>{money(uStat.cash_sales)}</TableCell>
                            <TableCell>{money(uStat.credit_sales)}</TableCell>
                            <TableCell>{money(uStat.expenses_total)}</TableCell>
                            <TableCell className="font-bold">{uStat.counted_difference > 0 ? '+' : ''}{money(uStat.counted_difference)}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </div>
                )}
              </CardContent>
            </Card>
          </>
        )}
      </div>
    );
  }

  function renderStartDialog() {
    return (
      <Dialog open={showStartDialog} onOpenChange={setShowStartDialog}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Play className="h-5 w-5 text-emerald-600" />
              {language === 'ar' ? 'فتح حصة جديدة' : 'Ouvrir une session'}
              {sessionCode && (
                <span className="font-mono text-sm bg-emerald-100 text-emerald-700 px-2 py-1 rounded ms-2">{sessionCode}</span>
              )}
            </DialogTitle>
            <DialogDescription>
              {language === 'ar' ? 'أدخل رصيد الصندوق الافتتاحي' : 'Entrez le solde d\'ouverture de la caisse'}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 mt-4">
            <div>
              <Label>{language === 'ar' ? 'رصيد الافتتاح' : 'Solde d\'ouverture'}</Label>
              <div className="relative mt-1">
                <Banknote className="absolute start-3 top-1/2 -translate-y-1/2 h-5 w-5 text-muted-foreground" />
                <Input
                  type="number"
                  value={openingCash}
                  onChange={(e) => setOpeningCash(parseFloat(e.target.value) || 0)}
                  className="ps-10 text-lg"
                  placeholder="0.00"
                  data-testid="opening-cash-input"
                />
              </div>
              <p className="text-xs text-muted-foreground mt-1">
                {language === 'ar' ? 'الرصيد الحالي في الصندوق' : 'Solde actuel de la caisse'}: {actualCash.toFixed(2)} {t.currency}
              </p>
            </div>
            <Button onClick={startSession} className="w-full gap-2 bg-emerald-600 hover:bg-emerald-700" data-testid="start-session-btn">
              <Play className="h-4 w-4" />
              {language === 'ar' ? 'بدء الحصة' : 'Démarrer la session'}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    );
  }

  function renderCloseDialog() {
    return (
      <AlertDialog open={showCloseDialog} onOpenChange={setShowCloseDialog}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle className="flex items-center gap-2">
              <StopCircle className="h-5 w-5 text-red-600" />
              {language === 'ar' ? 'غلق الحصة' : 'Fermer la session'}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {language === 'ar' ? 'تأكد من عد الصندوق قبل الغلق' : 'Vérifiez le comptage de la caisse avant de fermer'}
            </AlertDialogDescription>
          </AlertDialogHeader>
          
          {currentSession && currentStats && (
            <div className="space-y-4 my-4">
              <div className="p-4 bg-muted/50 rounded-lg space-y-2">
                <div className="flex justify-between">
                  <span>{language === 'ar' ? 'رصيد الافتتاح' : 'Solde ouverture'}</span>
                  <span className="font-semibold">{currentSession.opening_cash?.toFixed(2)} {t.currency}</span>
                </div>
                <div className="flex justify-between text-emerald-600">
                  <span>{language === 'ar' ? '+ المبيعات النقدية' : '+ Ventes espèces'}</span>
                  <span className="font-semibold">{currentStats.cashSales.toFixed(2)} {t.currency}</span>
                </div>
                <div className="flex justify-between pt-2 border-t font-bold">
                  <span>{language === 'ar' ? 'المتوقع في الصندوق' : 'Attendu en caisse'}</span>
                  <span>{currentStats.expectedCash.toFixed(2)} {t.currency}</span>
                </div>
              </div>

              <div>
                <Label>{language === 'ar' ? 'المبلغ الفعلي في الصندوق' : 'Montant réel en caisse'}</Label>
                <Input
                  type="number"
                  value={actualCash}
                  onChange={(e) => setActualCash(parseFloat(e.target.value) || 0)}
                  className="mt-1 text-lg"
                  data-testid="closing-cash-input"
                />
              </div>

              {actualCash !== currentStats.expectedCash && (
                <div className={`p-3 rounded-lg ${actualCash > currentStats.expectedCash ? 'bg-blue-50 text-blue-700' : 'bg-red-50 text-red-700'}`}>
                  <p className="font-semibold">
                    {language === 'ar' ? 'الفرق' : 'Différence'}: {(actualCash - currentStats.expectedCash).toFixed(2)} {t.currency}
                  </p>
                  <p className="text-sm">
                    {actualCash > currentStats.expectedCash 
                      ? (language === 'ar' ? 'فائض في الصندوق' : 'Excédent de caisse')
                      : (language === 'ar' ? 'عجز في الصندوق' : 'Déficit de caisse')}
                  </p>
                </div>
              )}

              <label className="flex items-center gap-2 p-3 rounded-lg border bg-emerald-50/50 dark:bg-emerald-900/10 cursor-pointer" data-testid="transfer-to-safe-row">
                <input
                  type="checkbox"
                  checked={transferToSafe}
                  onChange={(e) => setTransferToSafe(e.target.checked)}
                  className="w-4 h-4 accent-emerald-600"
                  data-testid="transfer-to-safe-checkbox"
                />
                <span className="text-sm">
                  {language === 'ar'
                    ? `تحويل المبلغ الفعلي (${actualCash.toFixed(2)} ${t.currency}) إلى الخزنة تلقائياً`
                    : `Transférer le montant réel (${actualCash.toFixed(2)}) au coffre automatiquement`}
                </span>
              </label>

              <div>
                <Label>{language === 'ar' ? 'ملاحظات (اختياري)' : 'Notes (optionnel)'}</Label>
                <Textarea
                  value={closingNotes}
                  onChange={(e) => setClosingNotes(e.target.value)}
                  placeholder={language === 'ar' ? 'أي ملاحظات عن الحصة...' : 'Notes sur la session...'}
                  className="mt-1"
                  rows={2}
                />
              </div>
            </div>
          )}

          <AlertDialogFooter>
            <AlertDialogCancel>{t.cancel}</AlertDialogCancel>
            <AlertDialogAction onClick={closeSession} className="bg-red-600 hover:bg-red-700" data-testid="confirm-close-btn">
              {language === 'ar' ? 'تأكيد الغلق' : 'Confirmer la fermeture'}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    );
  }

  function renderDetailsDialog() {
    const sess = sessionFull?.session || selectedSession || {};
    const S = sessionFull?.summary || null;
    const b = S?.bridge || {};
    const cur = t.currency;
    const methodKeys = Array.from(new Set((sessionFull?.sales || []).map(sl => String(sl.payment_method || sl.payment_type || 'cash'))));
    const shownInvoices = filteredDetSales;
    return (
      <Dialog open={showDetailsDialog} onOpenChange={setShowDetailsDialog}>
        <DialogContent className="max-w-5xl max-h-[92vh] overflow-y-auto" dir="rtl" data-testid="session-details-dialog">
          <DialogHeader>
            <DialogTitle className="flex items-center justify-between flex-wrap gap-2">
              <span className="flex items-center gap-2">
                <FileText className="h-5 w-5 text-primary" />
                {language === 'ar' ? 'تفاصيل الحصة' : 'Détails de la session'}
                {sess.code && <span className="font-mono text-sm bg-primary/10 text-primary px-2 py-0.5 rounded" data-testid="det-code">{sess.code}</span>}
              </span>
              <div className="flex items-center gap-2">
                <Button size="sm" variant="outline" onClick={printSessionStatement} disabled={!S} data-testid="session-print-btn"><Printer className="h-4 w-4 ml-1" />طباعة الكشف</Button>
                <Button size="sm" variant="outline" onClick={exportSessionCsv} disabled={!sessionFull} data-testid="session-csv-btn"><Download className="h-4 w-4 ml-1" />CSV</Button>
              </div>
            </DialogTitle>
          </DialogHeader>

          {sessionFullLoading && !S ? (
            <div className="py-14 text-center text-muted-foreground">جارٍ تحميل بيانات الحصة وفواتيرها وحركات الصندوق…</div>
          ) : sess && (
            <div className="space-y-4 mt-2" data-testid="session-details-content">
              {/* Identity & timing */}
              <div className="rounded-xl border p-3 bg-muted/30 flex flex-wrap items-center justify-between gap-3 text-xs">
                <div className="flex items-center gap-2">
                  <User className="h-4 w-4 text-primary" />
                  <span className="font-bold text-sm">{sess.user_name || sess.created_by || '—'}</span>
                  <Badge className={sess.status === 'open' ? 'bg-emerald-600 text-white' : 'bg-gray-200 text-gray-800'}>{sess.status === 'open' ? 'مفتوحة الآن' : 'مغلقة'}</Badge>
                </div>
                <div className="flex flex-wrap gap-x-4 gap-y-1 text-muted-foreground">
                  <span>الفتح: <b className="text-foreground" dir="ltr">{formatDate(sess.opened_at)}</b></span>
                  <span>الإغلاق: <b className="text-foreground" dir="ltr">{sess.closed_at ? formatDate(sess.closed_at) : '—'}</b></span>
                  <span>المدة: <b className="text-foreground">{S ? humanDuration(S.duration_minutes) : '—'}</b></span>
                </div>
              </div>

              {S && (
                <>
                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                    {/* Cash reconciliation */}
                    <div className="rounded-xl border-2 border-primary/25 p-4 space-y-2 bg-primary/[0.03]" data-testid="session-cash-bridge">
                      <p className="font-black text-sm text-primary mb-2 flex items-center gap-1.5"><Banknote className="h-4 w-4" />حركة الصندوق النقدية (كيف نحسب المتوقع؟)</p>
                      <div className="flex justify-between text-xs"><span>رصيد الافتتاح</span><b>{money(b.opening_cash)} {cur}</b></div>
                      <div className="flex justify-between text-xs text-emerald-700"><span>+ مقبوضات المبيعات النقدية بالصندوق</span><b>{money(b.cash_sales_in)}</b></div>
                      <div className="flex justify-between text-xs text-red-600"><span>− مرتجعات وحذف فواتير رُدّت للزبائن</span><b>{money(b.sale_refunds_out)}</b></div>
                      <div className="flex justify-between text-xs text-red-600">
                        <span>− مصاريف وسلف خرجت من الصندوق</span><b>{money(b.cash_expenses_out)}</b>
                      </div>
                      {S.worker_cash_expenses > 0 && <div className="text-[10px] text-muted-foreground pr-4">من المصاريف الكلية — سحوبات/أجور العمال (نقدًا وغير نقدي): {money(S.worker_cash_expenses)} دج</div>}
                      <div className="flex justify-between text-xs text-red-600"><span>− مشتريات صافية مدفوعة من الصندوق</span><b>{money(b.cash_purchases_net_out)}</b></div>
                      <div className="flex justify-between text-xs text-emerald-700"><span>+ تحصيلات ديون نقدية (صافي)</span><b>{money(b.debt_collections_net_in)}</b></div>
                      {Math.abs(b.other_net || 0) > 0.01 && <div className="flex justify-between text-xs"><span>± تحويلات أو حركات صندوق أخرى</span><b>{money(b.other_net)}</b></div>}
                      <div className="flex justify-between items-center border-t pt-2 mt-1 bg-white/70 rounded-lg px-2 py-1.5 font-black text-base">
                        <span>المتوقع الفعلي في الصندوق</span>
                        <span className="text-primary" data-testid="session-expected-cash">{money(S.expected_cash)} {cur}</span>
                      </div>
                      {S.status === 'closed' ? (
                        <>
                          <div className="flex justify-between text-sm"><span>المبلغ المعدود عند الإغلاق</span><b>{S.closing_cash != null ? money(S.closing_cash) : '—'} {cur}</b></div>
                          {S.uncounted_close ? (
                            <div className="rounded-lg bg-amber-50 border border-amber-200 p-2 text-xs text-amber-900" data-testid="session-uncounted-badge">
                              أُغلقت هذه الحصة بإدخال <b>0 دج</b> كمبلغ معدود — لذلك لا نعتبر الفرق عجزًا حقيقيًا. الفرق الحسابي الخام: {money(S.difference)} دج.
                            </div>
                          ) : (
                            <div className="flex justify-between items-center text-sm">
                              <span>الفرق (المعدود − المتوقع)</span>
                              <Badge className={Math.abs(S.difference || 0) < 0.5 ? 'bg-emerald-100 text-emerald-800' : (S.difference || 0) > 0 ? 'bg-blue-100 text-blue-800' : 'bg-red-100 text-red-800'} data-testid="session-difference-badge">
                                {(S.difference || 0) > 0 ? '+' : ''}{money(S.difference)} دج
                              </Badge>
                            </div>
                          )}
                          {S.cash_transferred_to_safe > 0 && <div className="flex justify-between text-xs text-muted-foreground"><span>المحوّل إلى الخزنة عند الغلق</span><b>{money(S.cash_transferred_to_safe)} {cur}</b></div>}
                        </>
                      ) : (
                        <p className="text-[11px] text-emerald-700 font-semibold">حصة مفتوحة — هذه الأرقام تُحسب حيًّا حسب الفواتير والمصاريف وحركات الصندوق منذ وقت الفتح حتى الآن.</p>
                      )}
                    </div>

                    {/* Sales & profit summary */}
                    <div className="space-y-3">
                      <div className="grid grid-cols-2 gap-2.5">
                        <div className="rounded-xl bg-emerald-50 p-3 text-center">
                          <p className="text-xs text-muted-foreground">إجمالي المبيعات ({S.sales_count} فاتورة)</p>
                          <p className="font-black text-lg text-emerald-700 mt-1" data-testid="session-total-sales">{money(S.total_sales)}</p>
                        </div>
                        <div className="rounded-xl bg-blue-50 p-3 text-center">
                          <p className="text-xs text-muted-foreground">إجمالي المدفوع من الزبائن</p>
                          <p className="font-black text-lg text-blue-700 mt-1">{money(S.paid_total)}</p>
                        </div>
                        <div className="rounded-xl bg-amber-50 p-3 text-center">
                          <p className="text-xs text-muted-foreground">الدين المتبقي على الزبائن</p>
                          <p className="font-black text-lg text-amber-700 mt-1">{money(S.credit_total)}</p>
                        </div>
                        <div className="rounded-xl bg-primary/10 p-3 text-center">
                          <p className="text-xs text-muted-foreground">الربح التشغيلي التقريبي</p>
                          <p className={`font-black text-lg mt-1 ${S.operating_profit >= 0 ? 'text-primary' : 'text-red-600'}`} data-testid="session-profit-approx">{money(S.operating_profit)}</p>
                        </div>
                      </div>
                      <p className="text-[11px] text-muted-foreground leading-relaxed">
                        الربح التشغيلي التقريبي = المبيعات − تكلفة البضاعة المقدّرة ({money(S.cogs)}) − مصاريف التشغيل غير العمالية ({money(S.operating_expenses)}).
                        لا تُطرح سحوبات/سلف العمال ولا مشتريات المخزون مرتين.
                      </p>
                      {S.cancelled_count > 0 && (
                        <div className="text-xs text-red-700 bg-red-50 rounded-lg p-2">فواتير ملغاة/مرتجعة خلال النافذة: <b>{S.cancelled_count}</b> بقيمة <b>{money(S.cancelled_total)} دج</b> (مستثناة من المبيعات الفعلية).</div>
                      )}
                      {S.top_products?.length > 0 && (
                        <div className="rounded-xl border p-2.5">
                          <p className="text-xs font-bold mb-1.5 flex items-center gap-1"><Layers className="h-3.5 w-3.5" />أعلى الأصناف مبيعًا في الحصة</p>
                          <div className="space-y-1 text-xs">
                            {S.top_products.slice(0, 5).map(tp => (
                              <div key={tp.product_id || tp.name} className="flex justify-between"><span className="truncate">{tp.name} <span className="text-muted-foreground">×{tp.qty}</span></span><b>{money(tp.total)}</b></div>
                            ))}
                          </div>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Payment methods & families */}
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div className="rounded-xl border p-3 space-y-1.5">
                      <p className="font-bold text-xs mb-1">المبيعات حسب طريقة الدفع</p>
                      {S.payment_methods.length === 0 ? <p className="text-xs text-muted-foreground">—</p> : S.payment_methods.map(pm => (
                        <div key={pm.key} className="flex justify-between text-xs border-b last:border-0 py-1">
                          <span>{pmLabel(pm.key)} <span className="text-muted-foreground">({pm.count})</span></span>
                          <span>إجمالي {money(pm.total)} · محصّل {money(pm.paid)}</span>
                        </div>
                      ))}
                    </div>
                    <div className="rounded-xl border p-3 space-y-1.5">
                      <p className="font-bold text-xs mb-1">المبيعات حسب العائلة</p>
                      {S.by_family.length === 0 ? <p className="text-xs text-muted-foreground">—</p> : S.by_family.slice(0, 8).map(fm => (
                        <div key={fm.family} className="flex justify-between text-xs border-b last:border-0 py-1">
                          <span>{fm.family} <span className="text-muted-foreground">({fm.qty})</span></span><b>{money(fm.total)}</b>
                        </div>
                      ))}
                    </div>
                  </div>

                  {/* Expenses & Purchases lists */}
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div className="rounded-xl border p-3">
                      <p className="font-bold text-xs mb-2">مصاريف مسجّلة خلال الحصة ({sessionFull?.expenses?.length || 0})</p>
                      <div className="max-h-40 overflow-y-auto space-y-1 text-xs">
                        {(sessionFull?.expenses || []).length === 0 && <p className="text-muted-foreground">لا مصاريف في هذه الحصة</p>}
                        {(sessionFull?.expenses || []).map(ex => (
                          <div key={ex.id} className="flex justify-between gap-2 border-b last:border-0 py-1">
                            <span className="truncate">{ex.title || ex.category} <span className="text-muted-foreground text-[10px]">({ex.category})</span></span>
                            <b className="text-red-600 shrink-0">{money(ex.amount)}</b>
                          </div>
                        ))}
                      </div>
                    </div>
                    <div className="rounded-xl border p-3">
                      <p className="font-bold text-xs mb-2">مشتريات مسجّلة خلال الحصة ({sessionFull?.purchases?.length || 0})</p>
                      <div className="max-h-40 overflow-y-auto space-y-1 text-xs">
                        {(sessionFull?.purchases || []).length === 0 && <p className="text-muted-foreground">لا مشتريات في هذه الحصة</p>}
                        {(sessionFull?.purchases || []).map(pr => (
                          <div key={pr.id} className="flex justify-between gap-2 border-b last:border-0 py-1">
                            <span className="truncate">{pr.supplier_name || pr.code || 'مورد'}</span>
                            <span className="shrink-0">إجمالي <b>{money(pr.total)}</b> · مدفوع <b className="text-emerald-700">{money(pr.paid_amount)}</b></span>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                </>
              )}

              {/* Invoices table */}
              <div className="rounded-lg border p-3 space-y-2" data-testid="session-invoices-box">
                <div className="flex items-center justify-between flex-wrap gap-2">
                  <p className="font-bold text-sm">فواتير الحصة المرتبطة ({sessionFull?.sales?.length || 0})</p>
                  <div className="flex items-center gap-2 flex-wrap">
                    <Input value={detQuery} onChange={e => setDetQuery(e.target.value)} placeholder="بحث برقم الفاتورة أو الزبون أو المنتج…" className="h-8 text-xs w-56" data-testid="det-search" />
                    <select value={detPmFilter} onChange={e => setDetPmFilter(e.target.value)} className="h-8 rounded-md border bg-background px-2 text-xs" data-testid="det-pm-filter">
                      <option value="all">كل طرق الدفع</option>
                      {methodKeys.map(k => <option key={k} value={k}>{pmLabel(k)}</option>)}
                    </select>
                  </div>
                </div>
                {!sessionFull ? (
                  <p className="text-xs text-muted-foreground py-4 text-center">جارٍ تحميل الفواتير…</p>
                ) : (
                  <div className="max-h-64 overflow-y-auto">
                    <table className="w-full text-xs">
                      <thead className="bg-muted/60 sticky top-0">
                        <tr>
                          <th className="p-2 text-right">الفاتورة</th><th className="p-2">الوقت</th><th className="p-2 text-right">الزبون</th>
                          <th className="p-2">الدفع</th><th className="p-2">الإجمالي</th><th className="p-2">المدفوع</th><th className="p-2">المتبقي</th>
                        </tr>
                      </thead>
                      <tbody>
                        {shownInvoices.length === 0 && <tr><td colSpan={7} className="text-center text-muted-foreground py-4">لا فواتير مطابقة</td></tr>}
                        {shownInvoices.map(sl => (
                          <tr key={sl.id} className="border-t hover:bg-muted/20">
                            <td className="p-2 font-mono" dir="ltr">{sl.invoice_number || sl.code || String(sl.id || '').slice(0, 8)}</td>
                            <td className="p-2 text-center whitespace-nowrap" dir="ltr">{fmtClock(sl.created_at)}</td>
                            <td className="p-2 text-right">{sl.customer_name || 'عميل نقدي'}</td>
                            <td className="p-2 text-center">{pmLabel(sl.payment_method || sl.payment_type)}</td>
                            <td className="p-2 text-center font-bold">{money(sl.total)}</td>
                            <td className="p-2 text-center text-emerald-700">{money(sl.paid_amount)}</td>
                            <td className="p-2 text-center text-red-600">{money(sl.remaining || 0)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              {sess.notes && <div className="p-3 bg-amber-50 rounded-lg text-xs"><b>ملاحظات الحصة:</b> {sess.notes}</div>}

              {/* Raw stored fields — at bottom for reference */}
              <details className="rounded-lg border p-3 text-xs" data-testid="session-all-fields">
                <summary className="font-bold cursor-pointer text-muted-foreground">البيانات الخام المخزّنة في وثيقة الحصة (للتقنيين)</summary>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1 max-h-48 overflow-y-auto mt-2">
                  {Object.entries(sess).map(([k, v]) => (
                    <div key={k} className="flex justify-between gap-2 border-b py-1">
                      <span className="text-muted-foreground font-semibold break-all" dir="ltr">{k}</span>
                      <span className="font-semibold text-left break-all" dir="auto">{v == null ? '—' : (typeof v === 'object' ? JSON.stringify(v) : String(v))}</span>
                    </div>
                  ))}
                </div>
              </details>
            </div>
          )}
        </DialogContent>
      </Dialog>
    );
  }

  function renderClosingReportDialog() {
    if (!closingReport) return null;
    
    const formatCurrency = (amount) => {
      return new Intl.NumberFormat('ar-DZ', { minimumFractionDigits: 2 }).format(amount || 0);
    };

    return (
      <Dialog open={showClosingReport} onOpenChange={(open) => {
        setShowClosingReport(open);
        if (!open) {
          toast.success(language === 'ar' ? 'تم غلق الحصة بنجاح' : 'Session fermée avec succès');
          setClosingReport(null);
        }
      }}>
        <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-xl">
              <FileText className="h-6 w-6 text-primary" />
              {language === 'ar' ? 'تقرير غلق الحصة' : 'Rapport de clôture'}
            </DialogTitle>
            <DialogDescription>
              {language === 'ar' ? 'ملخص شامل لنشاط الحصة' : 'Résumé complet de l\'activité de la session'}
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-6 mt-4">
            {/* Time Info */}
            <div className="flex justify-between items-center p-3 bg-muted rounded-lg">
              <div className="text-center">
                <p className="text-xs text-muted-foreground">{language === 'ar' ? 'وقت الفتح' : 'Ouverture'}</p>
                <p className="font-medium">{new Date(closingReport.openedAt).toLocaleTimeString('ar-DZ')}</p>
              </div>
              <div className="text-center">
                <Clock className="h-5 w-5 text-muted-foreground mx-auto" />
              </div>
              <div className="text-center">
                <p className="text-xs text-muted-foreground">{language === 'ar' ? 'وقت الغلق' : 'Fermeture'}</p>
                <p className="font-medium">{new Date(closingReport.closedAt).toLocaleTimeString('ar-DZ')}</p>
              </div>
            </div>

            {/* Cash Summary */}
            <div className="space-y-3">
              <h3 className="font-semibold flex items-center gap-2">
                <Banknote className="h-5 w-5 text-green-600" />
                {language === 'ar' ? 'ملخص الصندوق' : 'Résumé de la caisse'}
              </h3>
              <div className="grid grid-cols-2 gap-3">
                <div className="p-3 bg-blue-50 dark:bg-blue-950/30 rounded-lg">
                  <p className="text-xs text-muted-foreground">{language === 'ar' ? 'رصيد الافتتاح' : 'Solde d\'ouverture'}</p>
                  <p className="text-lg font-bold text-blue-600">{formatCurrency(closingReport.openingCash)} {t.currency}</p>
                </div>
                <div className="p-3 bg-green-50 dark:bg-green-950/30 rounded-lg">
                  <p className="text-xs text-muted-foreground">{language === 'ar' ? 'المبلغ المحصل' : 'Montant collecté'}</p>
                  <p className="text-lg font-bold text-green-600">{formatCurrency(closingReport.totalCollected)} {t.currency}</p>
                </div>
                <div className="p-3 bg-purple-50 dark:bg-purple-950/30 rounded-lg">
                  <p className="text-xs text-muted-foreground">{language === 'ar' ? 'المتوقع في الصندوق' : 'Attendu en caisse'}</p>
                  <p className="text-lg font-bold text-purple-600">{formatCurrency(closingReport.expectedCash)} {t.currency}</p>
                </div>
                <div className="p-3 bg-amber-50 dark:bg-amber-950/30 rounded-lg">
                  <p className="text-xs text-muted-foreground">{language === 'ar' ? 'الفعلي في الصندوق' : 'Réel en caisse'}</p>
                  <p className="text-lg font-bold text-amber-600">{formatCurrency(closingReport.closingCash)} {t.currency}</p>
                </div>
              </div>
              
              {closingReport.bridge && (
                <div className="p-3 bg-muted/30 rounded-lg text-xs space-y-1" data-testid="closing-bridge-box">
                  <p className="font-bold">تفاصيل مصادر حركة الصندوق:</p>
                  <div className="flex justify-between"><span>مقبوضات المبيعات النقدية</span><b>{money(closingReport.bridge.cash_sales_in)}</b></div>
                  {closingReport.bridge.sale_refunds_out > 0 && <div className="flex justify-between text-red-600"><span>مرتجعات/حذف فواتير من الصندوق</span><b>−{money(closingReport.bridge.sale_refunds_out)}</b></div>}
                  <div className="flex justify-between text-red-600"><span>مصاريف وسلف خرجت من الصندوق</span><b>−{money(closingReport.bridge.cash_expenses_out)}</b></div>
                  <div className="flex justify-between text-red-600"><span>مشتريات مدفوعة من الصندوق</span><b>−{money(closingReport.bridge.cash_purchases_net_out)}</b></div>
                </div>
              )}

              {/* Difference */}
              <div className={`p-3 rounded-lg flex items-center justify-between ${
                closingReport.cashDifference >= 0 
                  ? 'bg-green-100 dark:bg-green-950/50' 
                  : 'bg-red-100 dark:bg-red-950/50'
              }`}>
                <span className="font-medium">
                  {language === 'ar' ? 'الفرق' : 'Différence'}
                </span>
                <span className={`text-lg font-bold flex items-center gap-1 ${
                  closingReport.cashDifference >= 0 ? 'text-green-600' : 'text-red-600'
                }`}>
                  {closingReport.cashDifference >= 0 ? <TrendingUp className="h-4 w-4" /> : <TrendingDown className="h-4 w-4" />}
                  {closingReport.cashDifference >= 0 ? '+' : ''}{formatCurrency(closingReport.cashDifference)} {t.currency}
                </span>
              </div>

              {/* p291: تأكيد التحويل إلى الخزنة */}
              {closingReport.transferToSafe && (
                <div className="p-3 rounded-lg bg-emerald-50 dark:bg-emerald-950/40 border border-emerald-200 flex items-center justify-between" data-testid="safe-transfer-note">
                  <span className="font-medium">{language === 'ar' ? 'حُوِّلت الحصيلة الفعلية إلى الخزنة' : 'Recette transférée au coffre'}</span>
                  <span className="text-lg font-bold text-emerald-700">{formatCurrency(closingReport.closingCash)} {t.currency}</span>
                </div>
              )}
            </div>

            {/* Sales Summary */}
            <div className="space-y-3">
              <h3 className="font-semibold flex items-center gap-2">
                <BarChart3 className="h-5 w-5 text-primary" />
                {language === 'ar' ? 'ملخص المبيعات' : 'Résumé des ventes'}
              </h3>
              <div className="grid grid-cols-2 gap-3">
                <div className="p-3 border rounded-lg text-center">
                  <p className="text-2xl font-bold text-primary">{closingReport.salesCount}</p>
                  <p className="text-xs text-muted-foreground">{language === 'ar' ? 'عدد المبيعات' : 'Nombre de ventes'}</p>
                </div>
                <div className="p-3 border rounded-lg text-center">
                  <p className="text-2xl font-bold text-green-600">{formatCurrency(closingReport.totalSales)}</p>
                  <p className="text-xs text-muted-foreground">{language === 'ar' ? 'إجمالي المبيعات' : 'Total des ventes'}</p>
                </div>
              </div>

              {/* Sales by Payment Type */}
              <div className="border rounded-lg overflow-hidden">
                <Table>
                  <TableHeader>
                    <TableRow className="bg-muted/50">
                      <TableHead>{language === 'ar' ? 'طريقة الدفع' : 'Mode de paiement'}</TableHead>
                      <TableHead className="text-center">{language === 'ar' ? 'العدد' : 'Nombre'}</TableHead>
                      <TableHead className="text-left">{language === 'ar' ? 'المبلغ' : 'Montant'}</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {closingReport.salesByPaymentType.map(item => (
                      <TableRow key={item.type}>
                        <TableCell className="font-medium">{item.label}</TableCell>
                        <TableCell className="text-center">{item.count}</TableCell>
                        <TableCell>{formatCurrency(item.total)} {t.currency}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            </div>

            {/* Debts */}
            <div className="p-4 bg-red-50 dark:bg-red-950/30 rounded-lg space-y-2">
              <h3 className="font-semibold flex items-center gap-2 text-red-700 dark:text-red-400">
                <Lock className="h-5 w-5" />
                {language === 'ar' ? 'الديون' : 'Créances'}
              </h3>
              <div className="flex justify-between items-center">
                <span className="text-muted-foreground">{language === 'ar' ? 'إجمالي الديون الجديدة' : 'Total nouvelles créances'}</span>
                <span className="text-lg font-bold text-red-600">{formatCurrency(closingReport.totalDebts)} {t.currency}</span>
              </div>
            </div>

            {/* Top Customers */}
            {closingReport.topCustomers && closingReport.topCustomers.length > 0 && (
              <div className="space-y-3">
                <h3 className="font-semibold flex items-center gap-2">
                  <Users className="h-5 w-5 text-primary" />
                  {language === 'ar' ? 'أكثر الزبائن شراءً' : 'Meilleurs clients'}
                </h3>
                <div className="space-y-2">
                  {closingReport.topCustomers.map((customer, index) => (
                    <div key={`session-top-customer-${customer.id || customer.name || index}`} className="flex items-center justify-between p-2 bg-muted/50 rounded-lg">
                      <div className="flex items-center gap-2">
                        <span className="w-6 h-6 rounded-full bg-primary/10 flex items-center justify-center text-xs font-bold text-primary">
                          {index + 1}
                        </span>
                        <span>{customer.name}</span>
                        <Badge variant="outline" className="text-xs">{customer.count} {language === 'ar' ? 'عملية' : 'op.'}</Badge>
                      </div>
                      <span className="font-semibold">{formatCurrency(customer.total)} {t.currency}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Notes */}
            {closingReport.notes && (
              <div className="p-3 bg-amber-50 dark:bg-amber-950/30 rounded-lg">
                <p className="text-sm font-medium text-amber-700 dark:text-amber-400">{language === 'ar' ? 'ملاحظات' : 'Notes'}:</p>
                <p className="text-amber-600 dark:text-amber-300">{closingReport.notes}</p>
              </div>
            )}

            {/* Action Buttons */}
            <div className="space-y-4 pt-4">
              {/* Email Section */}
              <div className="p-4 bg-blue-50 dark:bg-blue-950/30 rounded-lg space-y-3">
                <h4 className="font-medium text-blue-800 dark:text-blue-200 flex items-center gap-2">
                  <Mail className="h-4 w-4" />
                  {language === 'ar' ? 'إرسال التقرير بالإيميل' : 'Envoyer par email'}
                </h4>
                <div className="flex gap-2">
                  <Input
                    type="email"
                    placeholder={language === 'ar' ? 'البريد الإلكتروني' : 'Email'}
                    value={reportEmail}
                    onChange={(e) => setReportEmail(e.target.value)}
                    className="flex-1"
                  />
                  <Button 
                    onClick={async () => {
                      if (!reportEmail) {
                        toast.error(language === 'ar' ? 'يرجى إدخال البريد الإلكتروني' : 'Veuillez entrer l\'email');
                        return;
                      }
                      setSendingEmail(true);
                      try {
                        await apiClient.post(`/email/send-session-report`, {
                          recipient_email: reportEmail,
                          session_id: closingReport.sessionId,
                          report_data: closingReport
                        });
                        toast.success(language === 'ar' ? 'تم إرسال التقرير بنجاح' : 'Rapport envoyé');
                        setReportEmail('');
                      } catch (error) {
                        toast.error(errText(error) ||  (language === 'ar' ? 'فشل إرسال التقرير' : 'Échec d\'envoi'));
                      } finally {
                        setSendingEmail(false);
                      }
                    }}
                    disabled={sendingEmail || !reportEmail}
                    className="bg-blue-600 hover:bg-blue-700"
                  >
                    {sendingEmail ? (
                      <RefreshCw className="h-4 w-4 animate-spin" />
                    ) : (
                      <Send className="h-4 w-4" />
                    )}
                  </Button>
                </div>
              </div>
              
              {/* Other Buttons */}
              <div className="flex gap-2">
                <Button 
                  variant="outline" 
                  className="flex-1"
                  onClick={() => window.print()}
                >
                  <FileText className="h-4 w-4 me-2" />
                  {language === 'ar' ? 'طباعة التقرير' : 'Imprimer'}
                </Button>
                <Button 
                  className="flex-1"
                  onClick={() => {
                    setShowClosingReport(false);
                    toast.success(language === 'ar' ? 'تم غلق الحصة بنجاح' : 'Session fermée avec succès');
                    setClosingReport(null);
                  }}
                >
                  {language === 'ar' ? 'إغلاق' : 'Fermer'}
                </Button>
              </div>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    );
  }
}
