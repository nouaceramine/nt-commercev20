// p625: شاشة الزبون الخلفية — تعرض المجموع الكلي لحظيًا من شاشة الكاشير (عامة، بلا تسجيل دخول)
// تستقبل السلة عبر BroadcastChannel + localStorage من نافذة POS على نفس الجهاز والمتصفح
import { useState, useEffect } from 'react';

const fmt = (n) => new Intl.NumberFormat('fr-DZ', { maximumFractionDigits: 2 }).format(n || 0);

const readSnap = () => {
  try { return JSON.parse(localStorage.getItem('nt_cust_display') || 'null'); } catch (_e) { return null; }
};

export default function CustomerDisplayPage() {
  const [snap, setSnap] = useState(readSnap);

  useEffect(() => {
    let ch = null;
    try {
      if ('BroadcastChannel' in window) {
        ch = new BroadcastChannel('nt-customer-display');
        ch.onmessage = (e) => setSnap(e.data);
      }
    } catch (_e) { /* متصفح قديم — يكفي الاستطلاع */ }
    const onStorage = (e) => {
      if (e.key === 'nt_cust_display' && e.newValue) {
        try { setSnap(JSON.parse(e.newValue)); } catch (_e2) { /* تجاهل */ }
      }
    };
    // استطلاع احتياطي كل 1.5 ثانية (بعض المتصفحات لا تطلق storage بين النوافذ دائمًا)
    const poll = setInterval(() => { const s2 = readSnap(); if (s2 && s2.ts) setSnap(s2); }, 1500);
    window.addEventListener('storage', onStorage);
    return () => { window.removeEventListener('storage', onStorage); clearInterval(poll); if (ch) ch.close(); };
  }, []);

  const total = snap?.total || 0;
  const lines = snap?.lines || [];

  return (
    <div dir="rtl" className="min-h-screen bg-gradient-to-b from-slate-950 via-slate-900 to-slate-950 text-white flex flex-col select-none overflow-hidden" data-testid="customer-display">
      <div className="text-center pt-[4vh]">
        <div className="font-black tracking-wide text-orange-400" style={{ fontSize: 'min(3.2vw, 6vh)' }}>GostoFood</div>
        <div className="text-slate-400 font-bold" style={{ fontSize: 'min(1.4vw, 2.6vh)' }}>أهلًا بكم — مرحبًا بكم</div>
      </div>
      <div className="flex-1 flex flex-col items-center justify-center px-6 min-h-0">
        {lines.length > 0 && (
          <div className="w-full max-w-3xl mb-[3vh] space-y-1.5 overflow-y-auto" style={{ maxHeight: '38vh' }}>
            {lines.map((l, i) => (
              <div key={i} className="flex items-center justify-between gap-3 border-b border-white/10 pb-1" data-testid={`cd-line-${i}`}>
                <span className="font-bold truncate" style={{ fontSize: 'min(1.5vw, 2.8vh)' }}>
                  {l.name}
                  {Array.isArray(l.removed) && l.removed.length > 0 && (
                    <span className="text-red-400 font-bold" style={{ fontSize: 'min(1.1vw, 2vh)' }}> — بدون: {l.removed.join('، ')}</span>
                  )}
                  {Array.isArray(l.mods) && l.mods.length > 0 && (
                    <span className="text-emerald-400 font-bold" style={{ fontSize: 'min(1.1vw, 2vh)' }}> + {l.mods.join(' + ')}</span>
                  )}
                </span>
                <span className="font-black shrink-0" dir="ltr" style={{ fontSize: 'min(1.5vw, 2.8vh)' }}>×{l.qty} · {fmt(l.price * l.qty)}</span>
              </div>
            ))}
          </div>
        )}
        <div className="font-bold text-slate-300" style={{ fontSize: 'min(2vw, 3.6vh)' }}>المجموع الكلي للطلب</div>
        <div className="leading-none font-black text-emerald-400 drop-shadow-lg" dir="ltr" style={{ fontSize: 'min(9vw, 20vh)' }} data-testid="cd-total">
          {fmt(total)}
        </div>
        <div className="font-black text-emerald-400" style={{ fontSize: 'min(3vw, 6vh)' }}>دج</div>
      </div>
      <div className="text-center pb-[3vh] font-bold text-slate-400" style={{ fontSize: 'min(1.5vw, 2.8vh)' }}>شكرًا لزيارتكم</div>
    </div>
  );
}
