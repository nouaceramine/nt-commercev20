import { Link } from 'react-router-dom';
import { ArrowRight, FileText } from 'lucide-react';
import { Button } from '../../components/ui/button';
import { Card, CardContent } from '../../components/ui/card';
import { useDocumentMeta } from '../../hooks/useDocumentMeta';

export default function TermsPage() {
  useDocumentMeta({
    title: 'شروط الاستخدام — NT Commerce',
    description: 'شروط وأحكام استخدام منصة NT Commerce.',
  });

  return (
    <div dir="rtl" className="min-h-screen bg-slate-50 py-12 px-4">
      <div className="max-w-3xl mx-auto space-y-6">
        <div className="flex items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-blue-600 text-white flex items-center justify-center">
              <FileText className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-2xl font-bold text-gray-900">شروط الاستخدام</h1>
              <p className="text-sm text-gray-500">آخر تحديث: ديسمبر 2026</p>
            </div>
          </div>
          <Button asChild variant="outline" size="sm">
            <Link to="/"><ArrowRight className="h-4 w-4 ml-1" /> الرئيسية</Link>
          </Button>
        </div>

        <Card>
          <CardContent className="p-6 sm:p-8 space-y-6 text-gray-700 leading-relaxed">
            <section className="space-y-2">
              <h2 className="text-lg font-semibold text-gray-900">1. قبول الشروط</h2>
              <p>باستخدامك لمنصة NT Commerce أو التسجيل فيها، فإنك توافق على الالتزام بهذه الشروط وسياسة الخصوصية المعمول بها.</p>
            </section>
            <section className="space-y-2">
              <h2 className="text-lg font-semibold text-gray-900">2. الحساب والمسؤولية</h2>
              <p>أنت مسؤول عن سرية بيانات دخول حسابك وصلاحيات موظفيك، وعن صحة البيانات التجارية والفواتير الصادرة من حسابك.</p>
            </section>
            <section className="space-y-2">
              <h2 className="text-lg font-semibold text-gray-900">3. الاشتراكات والتجربة المجانية</h2>
              <p>تتوفر فترة تجريبية مجانية وفق الباقة المعروضة، ويمكن ترقية أو إيقاف الاشتراك حسب شروط الفوترة المعتمدة داخل المنصة.</p>
            </section>
            <section className="space-y-2">
              <h2 className="text-lg font-semibold text-gray-900">4. الاستخدام المقبول</h2>
              <p>يُمنع استخدام المنصة في أي نشاط غير قانوني أو محاولة تجاوز الصلاحيات أو التأثير على استقرار الخدمة أو حسابات الآخرين.</p>
            </section>
            <section className="space-y-2">
              <h2 className="text-lg font-semibold text-gray-900">5. الدعم والتواصل</h2>
              <p>للاستفسارات القانونية أو الفنية تواصل معنا عبر <a href="mailto:contact@nt.dz" className="text-blue-600 hover:underline">contact@nt.dz</a> أو الهاتف <a href="tel:+213550552912" dir="ltr" className="text-blue-600 hover:underline">+213 550 55 29 12</a>.</p>
            </section>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
