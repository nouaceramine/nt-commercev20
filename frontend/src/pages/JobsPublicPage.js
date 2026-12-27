// p667: صفحة التوظيف العامة — رابط يُنشر على مواقع التواصل لاستقبال طلبات العمل.
// بلا تسجيل دخول. المهن المعروضة تأتي من قائمة عمال المطعم الفعلية.
import { useState, useEffect, useCallback } from 'react';
import { useParams } from 'react-router-dom';
import apiClient from '../lib/apiClient';
import { Briefcase, CheckCircle2, Send } from 'lucide-react';

export default function JobsPublicPage() {
  const { tenantId } = useParams();
  const [info, setInfo] = useState(null);   // {restaurant_name, positions}
  const [error, setError] = useState(false);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  const [name, setName] = useState('');
  const [phone, setPhone] = useState('');
  const [age, setAge] = useState('');
  const [position, setPosition] = useState('');
  const [otherPos, setOtherPos] = useState('');
  const [experience, setExperience] = useState('');
  const [notes, setNotes] = useState('');
  const [website, setWebsite] = useState(''); // مصيدة الروبوتات — مخفي
  const [err, setErr] = useState('');

  useEffect(() => {
    if (!tenantId) { setError(true); return; }
    apiClient.get(`/restaurant/public/jobs/${tenantId}`)
      .then(r => setInfo(r.data))
      .catch(() => setError(true));
  }, [tenantId]);

  const submit = useCallback(async () => {
    setErr('');
    if (name.trim().length < 2) { setErr('أدخل اسمك الكامل'); return; }
    if (!phone.trim()) { setErr('أدخل رقم هاتفك'); return; }
    const pos = position === '__other' ? otherPos.trim() : position;
    setBusy(true);
    try {
      await apiClient.post(`/restaurant/public/jobs/${tenantId}/apply`, {
        name: name.trim(), phone: phone.trim(), position: pos,
        age: age ? Number(age) : null,
        experience: experience.trim(), notes: notes.trim(), website,
      });
      setDone(true);
    } catch (e) {
      setErr(e?.response?.data?.detail || 'تعذّر إرسال الطلب — حاول مجددًا');
    } finally { setBusy(false); }
  }, [name, phone, age, position, otherPos, experience, notes, website, tenantId]);

  if (error) {
    return (
      <div dir="rtl" className="min-h-screen flex items-center justify-center bg-[#FBF7F1] p-6">
        <p className="font-bold" data-testid="jobs-error">{tenantId ? 'الرابط غير صالح' : 'رابط التوظيف غير مكتمل — اطلب الرابط الكامل من صاحب المطعم'}</p>
      </div>
    );
  }

  if (!info) {
    return (
      <div dir="rtl" className="min-h-screen flex items-center justify-center bg-[#FBF7F1]">
        <p className="text-stone-500" data-testid="jobs-loading">…جار التحميل</p>
      </div>
    );
  }

  return (
    <div dir="rtl" className="min-h-screen bg-[#FBF7F1]">
      <div className="max-w-md mx-auto p-4 space-y-4" data-testid="jobs-page">
        <div className="text-center pt-6 space-y-1">
          <div className="inline-flex items-center justify-center h-14 w-14 rounded-2xl bg-amber-700 text-white mb-2">
            <Briefcase className="h-7 w-7" />
          </div>
          <h1 className="text-2xl font-black text-stone-800" data-testid="jobs-title">مطلوب عمال</h1>
          <p className="text-stone-500 text-sm" data-testid="jobs-restaurant">{info.restaurant_name}</p>
          <p className="text-xs text-stone-400">املأ الاستمارة وسنتصل بك عند قبول طلبك</p>
        </div>

        {done ? (
          <div className="rounded-2xl border-2 border-emerald-300 bg-emerald-50 p-8 text-center space-y-3" data-testid="jobs-success">
            <CheckCircle2 className="h-12 w-12 text-emerald-600 mx-auto" />
            <h2 className="text-xl font-black text-emerald-700">تم استلام طلبك</h2>
            <p className="text-sm text-stone-600">شكرًا {name} — سنتصل بك على الرقم <span dir="ltr">{phone}</span> عند مراجعة الطلبات.</p>
          </div>
        ) : (
          <div className="rounded-2xl border bg-white p-4 space-y-3 shadow-sm" data-testid="jobs-form">
            <div>
              <label className="text-xs font-bold text-stone-600">الاسم الكامل *</label>
              <input value={name} onChange={e => setName(e.target.value)} data-testid="jobs-name"
                className="mt-1 w-full rounded-lg border px-3 py-2.5 text-sm bg-white" placeholder="مثال: محمد بن أحمد" />
            </div>
            <div className="grid grid-cols-3 gap-2">
              <div className="col-span-2">
                <label className="text-xs font-bold text-stone-600">رقم الهاتف *</label>
                <input value={phone} onChange={e => setPhone(e.target.value)} dir="ltr" data-testid="jobs-phone"
                  className="mt-1 w-full rounded-lg border px-3 py-2.5 text-sm bg-white text-left" placeholder="05xxxxxxxx" inputMode="tel" />
              </div>
              <div>
                <label className="text-xs font-bold text-stone-600">العمر</label>
                <input value={age} onChange={e => setAge(e.target.value.replace(/\D/g, '').slice(0, 2))} data-testid="jobs-age"
                  className="mt-1 w-full rounded-lg border px-3 py-2.5 text-sm bg-white" inputMode="numeric" placeholder="—" />
              </div>
            </div>
            <div>
              <label className="text-xs font-bold text-stone-600">المهنة المطلوبة</label>
              <div className="mt-1.5 flex flex-wrap gap-1.5" data-testid="jobs-positions">
                {info.positions.map(p => (
                  <button key={p} type="button" onClick={() => setPosition(p)} data-testid={`jobs-pos-${p}`}
                    className={`px-3 py-1.5 rounded-full text-xs font-bold border ${position === p ? 'bg-amber-700 text-white border-amber-700' : 'bg-white'}`}>
                    {p}
                  </button>
                ))}
                <button type="button" onClick={() => setPosition('__other')} data-testid="jobs-pos-other"
                  className={`px-3 py-1.5 rounded-full text-xs font-bold border ${position === '__other' ? 'bg-amber-700 text-white border-amber-700' : 'bg-white'}`}>
                  أخرى
                </button>
              </div>
              {position === '__other' && (
                <input value={otherPos} onChange={e => setOtherPos(e.target.value)} data-testid="jobs-pos-other-text"
                  className="mt-2 w-full rounded-lg border px-3 py-2.5 text-sm bg-white" placeholder="اذكر المهنة" />
              )}
            </div>
            <div>
              <label className="text-xs font-bold text-stone-600">خبرتك (اختياري)</label>
              <textarea value={experience} onChange={e => setExperience(e.target.value)} rows={2} data-testid="jobs-experience"
                className="mt-1 w-full rounded-lg border px-3 py-2.5 text-sm bg-white" placeholder="مثال: سنتان طباخ في مطعم…" />
            </div>
            <div>
              <label className="text-xs font-bold text-stone-600">ملاحظات (اختياري)</label>
              <textarea value={notes} onChange={e => setNotes(e.target.value)} rows={2} data-testid="jobs-notes"
                className="mt-1 w-full rounded-lg border px-3 py-2.5 text-sm bg-white" placeholder="أي شيء تريد إخبارنا به" />
            </div>
            {/* مصيدة الروبوتات — مخفية عن البشر */}
            <input value={website} onChange={e => setWebsite(e.target.value)} tabIndex={-1} autoComplete="off"
              style={{ position: 'absolute', left: '-9999px', opacity: 0, height: 0 }} aria-hidden="true" />
            {err && <p className="text-xs font-bold text-red-600" data-testid="jobs-err">{err}</p>}
            <button onClick={submit} disabled={busy} data-testid="jobs-submit"
              className="w-full rounded-xl bg-amber-700 text-white font-black py-3 text-sm flex items-center justify-center gap-2 disabled:opacity-50">
              <Send className="h-4 w-4" />{busy ? '…جار الإرسال' : 'إرسال الطلب'}
            </button>
          </div>
        )}
        <p className="text-center text-[10px] text-stone-400 pb-6">{info.restaurant_name}</p>
      </div>
    </div>
  );
}
