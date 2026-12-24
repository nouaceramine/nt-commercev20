import { useCallback, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Barcode,
  CalendarDays,
  Clock,
  FolderTree,
  Loader2,
  Package,
  Pencil,
  RefreshCw,
  Tag,
  Warehouse,
} from 'lucide-react';
import apiClient from '../lib/apiClient';
import { errText } from '../lib/errorText';
import { useLanguage } from '../contexts/LanguageContext';
import { useAuth } from '../contexts/AuthContext';
import { Layout } from '../components/Layout';
import { LazyImage } from '../components/LazyImage';
import PrintButton from '../components/print/PrintButton';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';

const EMPTY = '—';

function finiteNumber(value, fallback = 0) {
  const number = Number(value);
  return Number.isFinite(number) ? number : fallback;
}

function displayValue(value) {
  if (value === null || value === undefined || value === '') return EMPTY;
  if (Array.isArray(value)) return value.length ? value.join('، ') : EMPTY;
  if (typeof value === 'boolean') return value ? 'نعم' : 'لا';
  return String(value);
}

function formatDate(value) {
  if (!value) return EMPTY;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString('fr-DZ', {
    day: '2-digit', month: '2-digit', year: 'numeric',
    hour: '2-digit', minute: '2-digit',
  });
}

function DetailItem({ label, value, mono = false, testid }) {
  return (
    <div className="min-w-0 border-b border-border/70 py-3 last:border-b-0 sm:px-1" data-testid={testid}>
      <dt className="text-xs font-medium text-muted-foreground">{label}</dt>
      <dd className={`mt-1 break-words text-sm font-semibold text-foreground ${mono ? 'font-mono tabular-nums' : ''}`} dir="auto">
        {displayValue(value)}
      </dd>
    </div>
  );
}

function Section({ icon: Icon, title, children, testid }) {
  return (
    <Card className="overflow-hidden" data-testid={testid}>
      <CardHeader className="border-b bg-muted/20 py-4">
        <CardTitle className="flex items-center gap-2 text-base">
          <Icon className="h-4 w-4 text-primary" aria-hidden="true" />
          {title}
        </CardTitle>
      </CardHeader>
      <CardContent className="p-4 sm:p-5">{children}</CardContent>
    </Card>
  );
}

export default function InventoryProductDetailPage() {
  const { id } = useParams();
  const { t, language, isRTL } = useLanguage();
  const { isAdmin } = useAuth();
  const [product, setProduct] = useState(null);
  const [history, setHistory] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const isAr = language === 'ar';
  const BackArrow = isRTL ? ArrowRight : ArrowLeft;

  const labels = {
    title: isAr ? 'تفاصيل المنتج' : 'Détails du produit',
    back: isAr ? 'العودة إلى المنتجات' : 'Retour aux produits',
    edit: isAr ? 'تعديل المنتج' : 'Modifier le produit',
    retry: isAr ? 'إعادة المحاولة' : 'Réessayer',
    loadError: isAr ? 'تعذر تحميل تفاصيل المنتج' : 'Impossible de charger le produit',
    retail: isAr ? 'سعر البيع' : 'Prix de vente',
    purchase: isAr ? 'سعر الشراء' : 'Prix d’achat',
    stock: isAr ? 'المخزون الحالي' : 'Stock actuel',
    stockValue: isAr ? 'قيمة المخزون' : 'Valeur du stock',
    general: isAr ? 'الهوية والتصنيف' : 'Identité et classification',
    prices: isAr ? 'الأسعار والضريبة' : 'Prix et taxe',
    stockDetails: isAr ? 'المخزون والخصائص' : 'Stock et attributs',
    history: isAr ? 'التاريخ والنشاط' : 'Historique et activité',
    code: isAr ? 'كود المنتج' : 'Code article',
    barcode: isAr ? 'الباركود' : 'Code-barres',
    family: isAr ? 'العائلة' : 'Famille',
    brand: isAr ? 'الماركة' : 'Marque',
    otherName: isAr ? 'الاسم بالفرنسية' : 'Nom en arabe',
    description: isAr ? 'الوصف' : 'Description',
    wholesale: isAr ? 'سعر الجملة' : 'Prix de gros',
    superWholesale: isAr ? 'سعر الجملة الكبرى' : 'Prix super-gros',
    estimatedMargin: isAr ? 'هامش الربح التقديري' : 'Marge estimée',
    tax: isAr ? 'الضريبة' : 'Taxe',
    unit: isAr ? 'وحدة القياس' : 'Unité',
    threshold: isAr ? 'حد تنبيه المخزون' : 'Seuil d’alerte',
    location: isAr ? 'موقع التخزين' : 'Emplacement',
    packageQty: isAr ? 'الكمية في العبوة' : 'Qté par colis',
    color: isAr ? 'اللون' : 'Couleur',
    sizes: isAr ? 'المقاسات' : 'Tailles',
    models: isAr ? 'الموديلات المتوافقة' : 'Modèles compatibles',
    additionalBarcodes: isAr ? 'باركودات إضافية' : 'Codes-barres additionnels',
    scalePlu: isAr ? 'كود الميزان PLU' : 'Code balance PLU',
    notes: isAr ? 'ملاحظات داخلية' : 'Notes internes',
    created: isAr ? 'تاريخ الإنشاء' : 'Créé le',
    updated: isAr ? 'آخر تعديل' : 'Modifié le',
    lastPurchase: isAr ? 'آخر شراء' : 'Dernier achat',
    lastSale: isAr ? 'آخر بيع' : 'Dernière vente',
    blocked: isAr ? 'محجوب' : 'Bloqué',
    nonStockable: isAr ? 'غير مخزّن' : 'Non stocké',
    fixedPrice: isAr ? 'سعر ثابت' : 'Prix fixe',
    byWeight: isAr ? 'بيع بالوزن' : 'Vente au poids',
    serialTracking: isAr ? 'تتبع تسلسلي' : 'Suivi de série',
    lowStock: isAr ? 'مخزون منخفض' : 'Stock faible',
  };

  const fetchProduct = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [productResponse, historyResponse] = await Promise.all([
        apiClient.get(`/products/${id}`),
        apiClient.get(`/products/${id}/history`).catch(() => ({ data: null })),
      ]);
      setProduct(productResponse.data);
      setHistory(historyResponse.data);
    } catch (err) {
      setProduct(null);
      setHistory(null);
      setError(errText(err, labels.loadError));
    } finally {
      setLoading(false);
    }
  }, [id]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    fetchProduct();
  }, [fetchProduct]);

  if (loading) {
    return (
      <Layout>
        <div className="flex min-h-[60vh] items-center justify-center" data-testid="product-detail-loading">
          <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" aria-label={t.loading} />
        </div>
      </Layout>
    );
  }

  if (error || !product) {
    return (
      <Layout>
        <div className="mx-auto max-w-2xl py-10" data-testid="product-detail-error">
          <Link to="/products">
            <Button variant="ghost" size="sm" className="mb-4 gap-2">
              <BackArrow className="h-4 w-4" />{labels.back}
            </Button>
          </Link>
          <Card>
            <CardContent className="flex flex-col items-center gap-4 py-10 text-center">
              <AlertTriangle className="h-10 w-10 text-destructive" aria-hidden="true" />
              <div>
                <h1 className="text-xl font-bold">{labels.loadError}</h1>
                <p className="mt-2 text-sm text-muted-foreground">{error}</p>
              </div>
              <Button onClick={fetchProduct} className="min-h-11 gap-2" data-testid="retry-product-detail">
                <RefreshCw className="h-4 w-4" />{labels.retry}
              </Button>
            </CardContent>
          </Card>
        </div>
      </Layout>
    );
  }

  const primaryName = (isAr
    ? product.name_ar || product.name_en || product.name
    : product.name_en || product.name || product.name_ar) || labels.title;
  const secondaryName = isAr
    ? product.name_en || product.name
    : product.name_ar;
  const familyName = isAr
    ? product.family_name_ar || product.family_name
    : product.family_name || product.family_name_ar;
  const brandName = isAr
    ? product.brand_name_ar || product.brand_name
    : product.brand_name || product.brand_name_ar;
  const description = isAr
    ? product.description_ar || product.description_en
    : product.description_en || product.description_ar;
  const quantity = finiteNumber(product.quantity);
  const purchasePrice = finiteNumber(product.purchase_price);
  const threshold = finiteNumber(product.low_stock_threshold, 10);
  const isNonStockable = Boolean(product.is_non_stockable);
  const lowStock = !isNonStockable && quantity <= threshold;
  const stockValue = quantity * purchasePrice;
  const money = (value) => `${finiteNumber(value).toLocaleString('fr-DZ', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${t.currency}`;
  const flags = [
    product.is_blocked && [labels.blocked, 'destructive'],
    isNonStockable && [labels.nonStockable, 'secondary'],
    product.fixed_price && [labels.fixedPrice, 'outline'],
    product.sold_by_weight && [labels.byWeight, 'outline'],
    product.serial_number_tracking && [labels.serialTracking, 'outline'],
    lowStock && [labels.lowStock, 'destructive'],
  ].filter(Boolean);

  return (
    <Layout>
      <div className="mx-auto max-w-7xl space-y-5" data-testid="inventory-product-detail-page">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <Link to="/products">
            <Button variant="ghost" size="sm" className="min-h-11 gap-2" data-testid="back-to-products-btn">
              <BackArrow className="h-4 w-4" />{labels.back}
            </Button>
          </Link>
          <div className="flex items-center gap-2">
            <PrintButton docType="product" record={product} variant="outline" iconOnly={false} className="min-h-11" />
            {isAdmin && (
              <Link to={`/products/${id}/edit`}>
                <Button className="min-h-11 gap-2" data-testid="edit-product-detail-btn">
                  <Pencil className="h-4 w-4" />{labels.edit}
                </Button>
              </Link>
            )}
          </div>
        </div>

        <section className="grid overflow-hidden rounded-xl border bg-card lg:grid-cols-12" aria-labelledby="product-detail-title">
          <div className="bg-muted/25 p-4 sm:p-6 lg:col-span-4">
            {product.image_url ? (
              <LazyImage
                src={product.image_url}
                alt={primaryName}
                className="aspect-square w-full rounded-lg border bg-background object-cover"
                data-testid="product-detail-image"
              />
            ) : (
              <div className="flex aspect-square w-full items-center justify-center rounded-lg border bg-background" data-testid="product-detail-image-empty">
                <Package className="h-20 w-20 text-muted-foreground/40" aria-hidden="true" />
              </div>
            )}
          </div>
          <div className="border-t p-5 sm:p-7 lg:col-span-8 lg:border-s lg:border-t-0">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="mb-2 font-mono text-xs font-medium uppercase tracking-wide text-muted-foreground" data-testid="product-detail-code">
                  {displayValue(product.article_code)}
                </p>
                <h1 id="product-detail-title" className="break-words text-2xl font-bold leading-tight sm:text-3xl" data-testid="product-detail-name" dir="auto">
                  {primaryName}
                </h1>
                {secondaryName && secondaryName !== primaryName && (
                  <p className="mt-2 text-base text-muted-foreground" dir="auto">{secondaryName}</p>
                )}
              </div>
              {flags.length > 0 && (
                <div className="flex max-w-full flex-wrap gap-2">
                  {flags.map(([label, variant]) => <Badge key={label} variant={variant}>{label}</Badge>)}
                </div>
              )}
            </div>
            {description && <p className="mt-5 whitespace-pre-wrap text-sm leading-7 text-muted-foreground" dir="auto">{description}</p>}
            <dl className="mt-6 grid grid-cols-2 border-y sm:grid-cols-4">
              <div className="border-b border-e p-3 sm:border-b-0">
                <dt className="text-xs text-muted-foreground">{labels.retail}</dt>
                <dd className="mt-1 text-lg font-bold text-primary tabular-nums" data-testid="product-detail-retail-price">{money(product.retail_price ?? product.price)}</dd>
              </div>
              <div className="border-b p-3 sm:border-b-0 sm:border-e">
                <dt className="text-xs text-muted-foreground">{labels.stock}</dt>
                <dd className="mt-1 text-lg font-bold tabular-nums" data-testid="product-detail-quantity">
                  {isNonStockable ? EMPTY : `${quantity.toLocaleString('fr-DZ')} ${product.unit_of_measure || ''}`}
                </dd>
              </div>
              <div className="border-e p-3">
                <dt className="text-xs text-muted-foreground">{labels.purchase}</dt>
                <dd className="mt-1 text-lg font-bold tabular-nums">{money(purchasePrice)}</dd>
              </div>
              <div className="p-3">
                <dt className="text-xs text-muted-foreground">{labels.stockValue}</dt>
                <dd className="mt-1 text-lg font-bold tabular-nums" data-testid="product-detail-stock-value">{isNonStockable ? EMPTY : money(stockValue)}</dd>
              </div>
            </dl>
          </div>
        </section>

        <div className="grid items-start gap-5 lg:grid-cols-2">
          <Section icon={FolderTree} title={labels.general} testid="product-detail-general">
            <dl className="grid sm:grid-cols-2 sm:gap-x-5">
              <DetailItem label={labels.code} value={product.article_code} mono />
              <DetailItem label={labels.barcode} value={product.barcode} mono testid="product-detail-barcode" />
              <DetailItem label={labels.family} value={familyName} testid="product-detail-family" />
              <DetailItem label={labels.brand} value={brandName} />
              <DetailItem label={labels.otherName} value={secondaryName} />
              <DetailItem label={labels.additionalBarcodes} value={product.additional_barcodes} mono />
            </dl>
          </Section>

          <Section icon={Tag} title={labels.prices} testid="product-detail-prices">
            <dl className="grid sm:grid-cols-2 sm:gap-x-5">
              <DetailItem label={labels.retail} value={money(product.retail_price ?? product.price)} mono />
              <DetailItem label={labels.purchase} value={money(product.purchase_price)} mono />
              <DetailItem label={labels.wholesale} value={money(product.wholesale_price)} mono />
              <DetailItem label={labels.superWholesale} value={money(product.super_wholesale_price)} mono />
              <DetailItem label={labels.tax} value={`${finiteNumber(product.tax_rate).toLocaleString('fr-DZ')}%`} mono />
              <DetailItem label={labels.estimatedMargin} value={product.estimated_margin_pct == null ? EMPTY : `${finiteNumber(product.estimated_margin_pct).toLocaleString('fr-DZ')}%`} mono />
            </dl>
          </Section>

          <Section icon={Warehouse} title={labels.stockDetails} testid="product-detail-stock">
            <dl className="grid sm:grid-cols-2 sm:gap-x-5">
              <DetailItem label={labels.unit} value={product.unit_of_measure} mono />
              <DetailItem label={labels.threshold} value={product.low_stock_threshold} mono />
              <DetailItem label={labels.location} value={product.storage_location} />
              <DetailItem label={labels.packageQty} value={product.qty_per_package} mono />
              <DetailItem label={labels.color} value={product.color} />
              <DetailItem label={labels.sizes} value={product.sizes} />
              <DetailItem label={labels.models} value={product.compatible_models} />
              <DetailItem label={labels.scalePlu} value={product.scale_plu} mono />
            </dl>
            {isAdmin && product.internal_notes && (
              <div className="mt-4 border-t pt-4">
                <p className="text-xs font-medium text-muted-foreground">{labels.notes}</p>
                <p className="mt-2 whitespace-pre-wrap text-sm leading-6" dir="auto">{product.internal_notes}</p>
              </div>
            )}
          </Section>

          <Section icon={Clock} title={labels.history} testid="product-detail-history">
            <dl className="grid sm:grid-cols-2 sm:gap-x-5">
              <DetailItem label={labels.created} value={formatDate(history?.created_at || product.created_at)} mono />
              <DetailItem label={labels.updated} value={formatDate(history?.updated_at || product.updated_at)} mono />
              <DetailItem label={labels.lastPurchase} value={formatDate(history?.last_purchase_at || product.last_purchase_date)} mono testid="product-detail-last-purchase" />
              <DetailItem label={labels.lastSale} value={formatDate(history?.last_sale_at)} mono testid="product-detail-last-sale" />
            </dl>
            <div className="mt-4 flex items-center gap-2 border-t pt-4 text-xs text-muted-foreground">
              {history ? <CalendarDays className="h-4 w-4" /> : <Barcode className="h-4 w-4" />}
              <span>{isAr ? 'بيانات قراءة فقط من سجل المنتج الحالي.' : 'Données en lecture seule du registre actuel.'}</span>
            </div>
          </Section>
        </div>
      </div>
    </Layout>
  );
}
