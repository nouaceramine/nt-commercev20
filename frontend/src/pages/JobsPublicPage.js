// صفحة التوظيف العامة — رابط يُنشر على مواقع التواصل لاستقبال طلبات العمل.
// بلا تسجيل دخول. المهن المعروضة تأتي من قائمة عمال المطعم الفعلية.
// p673: خط داكن واضح التباين + الحالة العائلية (متزوج/أعزب) + صورة اختيارية مضغوطة.
import { useState, useEffect, useCallback } from 'react';
import { useParams } from 'react-router-dom';
import apiClient from '../lib/apiClient';
import { Briefcase, CheckCircle2, Send, User, ImagePlus, X } from 'lucide-react';

function compressPhoto(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('تعذّر قراءة ملف الصورة'));
    reader.onload = () => {
      const img = new Image();
      img.onerror = () => reject(new Error('الملف المختار ليس صورة صالحة'));
      img.onload = () => {
        const maxDim = 480;
        const iw = img.width || 480, ih = img.height || 480;
        const scale = Math.min(1, maxDim / Math.max(iw, ih));
        const w = Math.max(1, Math.round(iw * scale));
        const h = Math.max(1, Math.round(ih * scale));
        const canvas = document.createElement('canvas');
        canvas.width = w; canvas.height = h;
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, w, h);
        ctx.drawImage(img, 0, 0, w, h);
        let q = 0.78;
        let out = canvas.toDataURL('image/jpeg', q);
        while (out.length > 420000 && q > 0.35) { q -= 0.12; out = canvas.toDataURL('image/jpeg', q); }
        resolve(out);
      };
      img.src = reader.result;
    };
    reader.readAsDataURL(file);
  });
}

const INPUT_CLS = 'mt-1 w-full rounded-lg border border-stone-300 px-3 py-2.5 text-sm bg-white text-stone-900 placeholder:text-stone-400 focus:border-amber-600 focus:outline-none';

export default function JobsPublicPage() {
  const { tenantId } = useParams();
  const [info, setInfo] = useState(null);   // {restaurant_name, positions}
  const [error, setError] = useState(false);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  const [name, setName] = useState('');
  const [phone, setPhone] = useState('');
  const [age, setAge] = useState('');
  const [marital, setMarital] = useState('');
  const [position, setPosition] = useState('');
  const [otherPos, setOtherPos] = useState('');
  const [experience, setExperience] = useState('');
  const [notes, setNotes] = useState('');
  const [photo, setPhoto] = useState('');
  const [photoBusy, setPhotoBusy] = useState(false);
  const [website, setWebsite] = useState(''); // مصيدة الروبوتات — مخفي
  const [err, setErr] = useState('');

  useEffect(() => {
    if (!tenantId) { setError(true); return; }
    apiClient.get(`/restaurant/public/jobs/${tenantId}`)
      .then(r => setInfo(r.data))
      .catch(() => setError(true));
  }, [tenantId]);

  const onPhotoChange = async (e) => {
    const f = e.target.files && e.target.files[0];
    setErr('');
    if (!f) return;
    if (!f.type || !f.type.startsWith('image/')) { setErr('اختر ملف صورة صالحًا'); e.target.value = ''; return; }
    setPhotoBusy(true);
    try {
      const dataUrl = await compressPhoto(f);
      setPhoto(dataUrl);
    } catch (ex) {
      setErr(ex?.message || 'تعذّرت معالجة الصورة');
    } finally {
      setPhotoBusy(false);
      e.target.value = '';
    }
  };

  const submit = useCallback(async () => {
    setErr('');
    if (name.trim().length < 2) { setErr('أدخل اسمك الكامل'); return; }
    if (!phone.trim()) { setErr('أدخل رقم هاتفك'); return; }
    if (marital !== 'متزوج' && marital !== 'أعزب') { setErr('اختر الحالة العائلية: متزوج أو أعزب'); return; }
    const pos = position === '__other' ? otherPos.trim() : position;
    setBusy(true);
    try {
      await apiClient.post(`/restaurant/public/jobs/${tenantId}/apply`, {
        name: name.trim(), phone: phone.trim(), position: pos,
        age: age ? Number(age) : null,
        marital_status: marital,
        photo: photo || '',
        experience: experience.trim(), notes: notes.trim(), website,
      });
      setDone(true);
    } catch (e) {
      const d = e?.response?.data?.detail;
      setErr(typeof d === 'string' ? d : 'تعذّر إرسال الطلب — حاول مجددًا');
    } finally { setBusy(false); }
  }, [name, phone, age, marital, photo, position, otherPos, experience, notes, website, tenantId]);

  if (error) {
    return (
      <div dir="rtl" className="min-h-screen flex items-center justify-center bg-[#FBF7F1] p-6 text-stone-900">
        <p className="font-bold text-stone-900 text-lg" data-testid="jobs-error">{tenantId ? 'الرابط غير صالح' : 'رابط التوظيف غير مكتمل — اطلب الرابط الكامل من صاحب المطعم'}</p>
      </div>
    );
  }

  if (!info) {
    return (
      <div dir="rtl" className="min-h-screen flex items-center justify-center bg-[#FBF7F1] text-stone-900">
        <p className="text-stone-700 font-bold text-lg" data-testid="jobs-loading">…جار التحميل</p>
      </div>
    );
  }

  return (
    <div dir="rtl" className="min-h-screen bg-[#FBF7F1] text-stone-900">
      <div className="max-w-md mx-auto p-4 space-y-4" data-testid="jobs-page">
        <div className="text-center pt-6 space-y-1 text-stone-900">
          <div className="inline-flex items-center justify-center h-14 w-14 rounded-2xl bg-amber-700 text-white mb-2">
            <Briefcase className="h-7 w-7" />
          </div>
          <h1 className="text-2xl font-black text-stone-900" data-testid="jobs-title">مطلوب عمال</h1>
          <p className="text-stone-800 font-bold text-base" data-testid="jobs-restaurant">{info.restaurant_name}</p>
          <p className="text-sm font-medium text-stone-700">املأ الاستمارة وسنتصل بك عند قبول طلبك</p>
        </div>

        {done ? (
          <div className="rounded-2xl border-2 border-emerald-400 bg-emerald-50 p-8 text-center space-y-3 text-stone-900" data-testid="jobs-success">
            <CheckCircle2 className="h-12 w-12 text-emerald-600 mx-auto" />
            <h2 className="text-xl font-black text-emerald-800">تم استلام طلبك</h2>
            <p className="text-sm font-medium text-stone-800">شكرًا {name} — سنتصل بك على الرقم <span dir="ltr" className="font-bold">{phone}</span> عند مراجعة الطلبات.</p>
          </div>
        ) : (
          <div className="rounded-2xl border-2 border-stone-200 bg-white p-4 space-y-3.5 shadow-sm text-stone-900" data-testid="jobs-form">
            <div>
              <label className="text-sm font-bold text-stone-800">الاسم الكامل *</label>
              <input value={name} onChange={e => setName(e.target.value)} data-testid="jobs-name"
                className={INPUT_CLS} placeholder="مثال: محمد بن أحمد" />
            </div>
            <div className="grid grid-cols-3 gap-2">
              <div className="col-span-2">
                <label className="text-sm font-bold text-stone-800">رقم الهاتف *</label>
                <input value={phone} onChange={e => setPhone(e.target.value)} dir="ltr" data-testid="jobs-phone"
                  className={`${INPUT_CLS} text-left`} placeholder="05xxxxxxxx" inputMode="tel" />
              </div>
              <div>
                <label className="text-sm font-bold text-stone-800">العمر</label>
                <input value={age} onChange={e => setAge(e.target.value.replace(/\D/g, '').slice(0, 2))} data-testid="jobs-age"
                  className={INPUT_CLS} inputMode="numeric" placeholder="—" />
              </div>
            </div>
            <div data-testid="jobs-marital-wrap">
              <label className="text-sm font-bold text-stone-800 flex items-center gap-1"><User className="h-4 w-4" />الحالة العائلية *</label>
              <div className="mt-1.5 grid grid-cols-2 gap-2">
                {['أعزب', 'متزوج'].map(v => (
                  <button key={v} type="button" onClick={() => setMarital(v)} data-testid={`jobs-marital-${v}`}
                    className={`py-2.5 rounded-lg text-sm font-bold border-2 ${marital === v ? 'bg-amber-700 text-white border-amber-700' : 'bg-white text-stone-900 border-stone-300 hover:border-amber-500'}`}>
                    {v}
                  </button>
                ))}
              </div>
              <select value={marital} onChange={e => setMarital(e.target.value)} data-testid="jobs-marital"
                className={`${INPUT_CLS} font-bold`}>
                <option value="" className="text-stone-900">— اختر من القائمة أو الأزرار أعلاه —</option>
                <option value="متزوج" className="text-stone-900">متزوج</option>
                <option value="أعزب" className="text-stone-900">أعزب</option>
              </select>
            </div>
            <div>
              <label className="text-sm font-bold text-stone-800">المهنة المطلوبة</label>
              <div className="mt-1.5 flex flex-wrap gap-1.5" data-testid="jobs-positions">
                {(info.positions || []).map(p => (
                  <button key={p} type="button" onClick={() => setPosition(p)} data-testid={`jobs-pos-${p}`}
                    className={`px-3 py-1.5 rounded-full text-xs font-bold border-2 ${position === p ? 'bg-amber-700 text-white border-amber-700' : 'bg-white text-stone-900 border-stone-300 hover:border-amber-500'}`}>
                    {p}
                  </button>
                ))}
                <button type="button" onClick={() => setPosition('__other')} data-testid="jobs-pos-other"
                  className={`px-3 py-1.5 rounded-full text-xs font-bold border-2 ${position === '__other' ? 'bg-amber-700 text-white border-amber-700' : 'bg-white text-stone-900 border-stone-300 hover:border-amber-500'}`}>
                  أخرى
                </button>
              </div>
              {position === '__other' && (
                <input value={otherPos} onChange={e => setOtherPos(e.target.value)} data-testid="jobs-pos-other-text"
                  className={INPUT_CLS} placeholder="اذكر المهنة" />
              )}
            </div>
            <div>
              <label className="text-sm font-bold text-stone-800">الصورة الشخصية (اختياري)</label>
              <div className="mt-1.5 flex items-center gap-3">
                {photo ? (
                  <div className="relative">
                    <img src={photo} alt="معاينة الصورة" className="h-20 w-20 rounded-xl object-cover border-2 border-stone-300" data-testid="jobs-photo-preview" />
                    <button type="button" onClick={() => setPhoto('')} data-testid="jobs-photo-remove"
                      className="absolute -top-2 -left-2 h-6 w-6 rounded-full bg-red-600 text-white flex items-center justify-center">
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ) : (
                  <label className="flex items-center gap-2 px-3 py-2.5 rounded-lg border-2 border-dashed border-stone-300 bg-stone-50 text-stone-800 text-xs font-bold cursor-pointer hover:border-amber-600" data-testid="jobs-photo-label">
                    <ImagePlus className="h-4 w-4" />
                    <span>{photoBusy ? '…جار تجهيز الصورة' : 'اختر صورة من جهازك أو صوّر نفسك'}</span>
                    <input type="file" accept="image/*" onChange={onPhotoChange} className="hidden" data-testid="jobs-photo" />
                  </label>
                )}
                {photo && (
                  <label className="text-xs font-bold text-amber-800 underline cursor-pointer">
                    تغيير الصورة
                    <input type="file" accept="image/*" onChange={onPhotoChange} className="hidden" data-testid="jobs-photo-again" />
                  </label>
                )}
              </div>
            </div>
            <div>
              <label className="text-sm font-bold text-stone-800">خبرتك (اختياري)</label>
              <textarea value={experience} onChange={e => setExperience(e.target.value)} rows={2} data-testid="jobs-experience"
                className={INPUT_CLS} placeholder="مثال: سنتان طباخ في مطعم…" />
            </div>
            <div>
              <label className="text-sm font-bold text-stone-800">ملاحظات (اختياري)</label>
              <textarea value={notes} onChange={e => setNotes(e.target.value)} rows={2} data-testid="jobs-notes"
                className={INPUT_CLS} placeholder="أي شيء تريد إخبارنا به" />
            </div>
            {/* مصيدة الروبوتات — مخفية عن البشر */}
            <input value={website} onChange={e => setWebsite(e.target.value)} tabIndex={-1} autoComplete="off"
              style={{ position: 'absolute', left: '-9999px', opacity: 0, height: 0 }} aria-hidden="true" />
            {err && <p className="text-sm font-bold text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2" data-testid="jobs-err">{err}</p>}
            <button onClick={submit} disabled={busy || photoBusy} data-testid="jobs-submit"
              className="w-full rounded-xl bg-amber-700 text-white font-black py-3 text-base flex items-center justify-center gap-2 disabled:opacity-50">
              <Send className="h-4 w-4" />{busy ? '…جار الإرسال' : 'إرسال الطلب'}
            </button>
          </div>
        )}
        <p className="text-center text-xs font-medium text-stone-700 pb-6">{info.restaurant_name}</p>
      </div>
    </div>
  );
}
