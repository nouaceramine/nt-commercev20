// p666: بوابة رصيد العامل — صفحة عامة بلا تسجيل دخول، يصلها العامل برابط QR.
// تعرض: الرصيد الحالي، المتراكم، السلف، التسديدات، والحركات بتاريخها ووقتها.
import { useState, useEffect, useCallback } from 'react';
import { useParams } from 'react-router-dom';
import apiClient from '../lib/apiClient';
import { Wallet, HandCoins, Banknote, UserCheck, UserX, Clock, RefreshCw } from 'lucide-react';

const fmt = (n) => (Number(n) || 0).toLocaleString('fr-FR');
const DAY_AR = ['الأحد', 'الاثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة', 'السبت'];
const PERIOD_AR = { daily: 'يومي', weekly: 'أسبوعي', monthly: 'شهري' };

const fmtTime = (t) => (t || '').replace('T', ' ').slice(0, 16);

export default function WorkerBalancePage() {
  const { tenantId, token } = useParams();
  const [data, setData] = useState(null);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    try {
      const r = await apiClient.get(`/restaurant/public/worker-portal/${tenantId}/${token}`);
      setData(r.data);
      setError('');
    } catch (_e) {
      setError('الرابط غير صالح أو أُبطل — راجع الإدارة للحصول على رابط جديد.');
    }
  }, [tenantId, token]);

  useEffect(() => { load(); }, [load]);

  if (error) {
    return (
      <div dir="rtl" className="min-h-screen flex items-center justify-center bg-background p-6">
        <div className="text-center space-y-2" data-testid="portal-error">
          <div className="text-4xl">🔗</div>
          <p className="font-bold">{error}</p>
        </div>
      </div>
    );
  }

  if (!data) {
    return (
      <div dir="rtl" className="min-h-screen flex items-center justify-center bg-background">
        <p className="text-muted-foreground" data-testid="portal-loading">…جار التحميل</p>
      </div>
    );
  }

  const w = data.worker || {};
  const kindChip = (r) => r.kind === 'attendance'
    ? (r.present
      ? <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-100 text-emerald-700 inline-flex items-center gap-1"><UserCheck className="h-3 w-3" />حضور</span>
      : <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-muted text-muted-foreground inline-flex items-center gap-1"><UserX className="h-3 w-3" />غياب</span>)
    : r.kind === 'advance'
      ? <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-orange-100 text-orange-700 inline-flex items-center gap-1"><HandCoins className="h-3 w-3" />سلفة</span>
      : <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-blue-100 text-blue-700 inline-flex items-center gap-1"><Banknote className="h-3 w-3" />تسديد</span>;

  return (
    <div dir="rtl" className="min-h-screen bg-background">
      <div className="max-w-md mx-auto p-4 space-y-4" data-testid="portal-page">
        {/* الترويسة */}
        <div className="text-center space-y-1 pt-4">
          <div className="text-xs text-muted-foreground">{data.restaurant_name}</div>
          <h1 className="text-2xl font-black" data-testid="portal-worker-name">{w.name}</h1>
          {w.role && <div className="text-sm text-muted-foreground" data-testid="portal-worker-role">{w.role}</div>}
          {(w.work_start && w.work_end) && (
            <div className="text-xs text-muted-foreground inline-flex items-center gap-1" data-testid="portal-worker-schedule">
              <Clock className="h-3 w-3" />
              <span dir="ltr">{w.work_start} – {w.work_end}</span>
              {Array.isArray(w.work_days) && w.work_days.length > 0 && (
                <span> · {w.work_days.map(d => DAY_AR[d]).join('، ')}</span>
              )}
            </div>
          )}
          <div className="text-[11px] text-muted-foreground">
            الأجر: {fmt(w.wage_amount)} دج / {PERIOD_AR[w.wage_period] || 'يومي'}
            {w.wage_period !== 'daily' && ` (المعدل اليومي: ${fmt(w.daily_wage)} دج)`}
          </div>
        </div>

        {/* الرصيد */}
        <div className={`rounded-2xl border-2 p-5 text-center ${data.balance > 0 ? 'border-red-300 bg-red-50 dark:bg-red-950/20' : 'border-emerald-300 bg-emerald-50 dark:bg-emerald-950/20'}`}
          data-testid="portal-balance-card">
          <div className="text-xs text-muted-foreground flex items-center justify-center gap-1">
            <Wallet className="h-3.5 w-3.5" />رصيدك الحالي (مستحقات لك عند الإدارة)
          </div>
          <div className={`text-4xl font-black mt-1 ${data.balance > 0 ? 'text-red-600' : 'text-emerald-600'}`} data-testid="portal-balance">
            {fmt(data.balance)} <span className="text-lg">دج</span>
          </div>
        </div>

        {/* المجاميع */}
        <div className="grid grid-cols-3 gap-2 text-center text-xs">
          <div className="rounded-xl border p-2">
            <div className="text-muted-foreground">أيام الحضور</div>
            <div className="font-black text-base" data-testid="portal-days">{data.present_days}</div>
          </div>
          <div className="rounded-xl border p-2">
            <div className="text-muted-foreground">المتراكم</div>
            <div className="font-black text-base" data-testid="portal-accrued">{fmt(data.wages_accrued)}</div>
          </div>
          <div className="rounded-xl border p-2">
            <div className="text-muted-foreground">سلف + تسديدات</div>
            <div className="font-black text-base text-orange-600" data-testid="portal-taken">
              {fmt((data.advances_total || 0) + (data.payouts_total || 0))}
            </div>
          </div>
        </div>

        {/* الحركات */}
        <div className="rounded-xl border" data-testid="portal-rows">
          <div className="flex items-center justify-between px-3 py-2 border-b">
            <h2 className="text-sm font-bold">حركاتك (الأحدث أولًا)</h2>
            <button onClick={load} className="text-muted-foreground" data-testid="portal-refresh" aria-label="تحديث">
              <RefreshCw className="h-4 w-4" />
            </button>
          </div>
          <div className="max-h-[50vh] overflow-y-auto">
            {(data.rows || []).length === 0 && (
              <p className="text-center text-xs text-muted-foreground py-6">لا حركات بعد</p>
            )}
            {(data.rows || []).map((r, i) => (
              <div key={i} className="flex items-center justify-between px-3 py-2 border-b last:border-0 text-sm">
                <div className="flex items-center gap-2 min-w-0">
                  {kindChip(r)}
                  <div className="min-w-0">
                    <div className="text-[11px] text-muted-foreground" dir="ltr">{r.date}{r.time ? ` ${fmtTime(r.time).slice(11)}` : ''}</div>
                    {r.notes && <div className="text-[10px] text-muted-foreground truncate">{r.notes}</div>}
                  </div>
                </div>
                <span className={`font-bold shrink-0 ${r.kind === 'attendance' ? 'text-emerald-600' : 'text-red-600'}`} dir="ltr">
                  {r.kind === 'attendance' ? '+' : '-'}{fmt(r.amount)}
                </span>
              </div>
            ))}
          </div>
        </div>

        <p className="text-center text-[10px] text-muted-foreground pb-6">
          الرصيد = الأجور المتراكمة عن أيام الحضور − السلف − التسديدات
        </p>
      </div>
    </div>
  );
}
