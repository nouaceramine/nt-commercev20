import { Link } from 'react-router-dom';
import { ArrowRight, ShieldCheck } from 'lucide-react';
import { Button } from '../../components/ui/button';
import { Card, CardContent } from '../../components/ui/card';
import { useDocumentMeta } from '../../hooks/useDocumentMeta';

export default function PrivacyPage() {
  useDocumentMeta({
    title: 'سياسة الخصوصية — NT Commerce',
    description: 'سياسة خصوصية وحماية البيانات في منصة NT Commerce.',
  });

  return (
    <div dir="rtl" className="min-h-screen bg-slate-50 py-12 px-4">
      <div className="max-w-3xl mx-auto space-y-6">
        <div className="flex items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-blue-600 text-white flex items-center justify-center">
              <ShieldCheck className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-2xl font-bold text-gray-900">سياسة الخصوصية</h1>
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
              <h2 className="text-lg font-semibold text-gray-900">1. البيانات التي نجمعها</h2>
              <p>تجمع منصة NT Commerce البيانات اللازمة لتشغيل حسابك التجاري مثل اسم المؤسسة، البريد الإلكتروني، رقم الهاتف، وبيانات المنتجات والمبيعات والمخزون والزبائن التي تدخلها بنفسك.</p>
            </section>
            <section className="space-y-2">
              <h2 className="text-lg font-semibold text-gray-900">2. عزل البيانات وأمنها</h2>
              <p>يُخصَّص لكل مشترك قاعدة بيانات مستقلة ومعزولة، مع تشفير الأسرار ومفاتيح التكامل باستخدام <bdi dir="ltr" className="inline-block whitespace-nowrap">AES-256-GCM</bdi> وحماية الاتصال عبر HTTPS.</p>
            </section>
            <section className="space-y-2">
              <h2 className="text-lg font-semibold text-gray-900">3. استخدام البيانات ومشاركتها</h2>
              <p>تُستخدم بياناتك حصرياً لتقديم خدمات المنصة وتشغيل التكاملات التي تفعّلها (مثل شركات الشحن والمتاجر الإلكترونية). لا نبيع بياناتك لأي طرف ثالث.</p>
            </section>
            <section className="space-y-2">
              <h2 className="text-lg font-semibold text-gray-900">4. حقوقك والتواصل</h2>
              <p>يمكنك طلب تصدير بياناتك أو تعديلها أو حذف حسابك في أي وقت عبر التواصل معنا على <a href="mailto:contact@nt.dz" className="text-blue-600 hover:underline">contact@nt.dz</a> أو الهاتف <a href="tel:+213550552912" dir="ltr" className="text-blue-600 hover:underline">+213 550 55 29 12</a>.</p>
            </section>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
