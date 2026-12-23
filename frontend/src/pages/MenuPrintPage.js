// p643+p644: مصمم المنيو المطبوع — تحديد المنتجات بالعائلة وتنسيق منيو أنيق للطباعة
// p644: تجميع متغيرات الحجم في سطر واحد + رمز QR للمنيو العام
import { useState, useEffect, useMemo } from 'react';
import apiClient from '../lib/apiClient';
import { toast } from 'sonner';
import { errText } from '../lib/errorText';
import { useLanguage } from '../contexts/LanguageContext';
import { Layout } from '../components/Layout';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Card, CardContent } from '../components/ui/card';
import { QRCodeCanvas } from 'qrcode.react';
import { Printer, RefreshCw, CheckSquare, Square } from 'lucide-react';

const FONTS = { sm: 12, md: 15, lg: 18 };
// p644: نفس تعبير POS — يلتقط لاحقة الحجم من نهاية الاسم
const SIZE_RE = /\s+(?:حجم\s*(MEGA|XL|L)|(قطعة|بلاطو|نصف|غير ربع|كامل|كويس|صدر)|(MEGA|XL|L|Part|Plateau|½|¾|entier|entière|grand))$/;
const SIZE_ORDER = { 'كويس': -2, 'صدر': -1, 'قطعة': 0, 'Part': 0, 'نصف': 0, '½': 0, 'L': 1, 'غير ربع': 1, '¾': 1, 'XL': 2, 'كامل': 2, 'entier': 2, 'entière': 2, 'grand': 2, 'MEGA': 3, 'بلاطو': 4, 'Plateau': 4 };

export default function MenuPrintPage() {
  const { language } = useLanguage();
  const isAr = language === 'ar';
  const dir = isAr ? 'rtl' : 'ltr';
  const [products, setProducts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [sel, setSel] = useState({});          // {product_id: true}
  // خيارات التنسيق
  const [title, setTitle] = useState('');
  const [cols, setCols] = useState(2);
  const [showImg, setShowImg] = useState(true);
  const [showPrice, setShowPrice] = useState(true);
  const [fontSize, setFontSize] = useState('md');
  const [frame, setFrame] = useState(true);     // إطار زخرفي حول المنيو
  const [groupSizes, setGroupSizes] = useState(true);  // p644: متغيرات الحجم في سطر واحد (مارغريت L/XL/MEGA)
  const [showQr, setShowQr] = useState(true);   // p644: رمز QR للمنيو العام أسفل المنيو
  const tenantId = useMemo(() => {
    try { return JSON.parse(localStorage.getItem('user') || '{}').tenant_id || ''; } catch (_e) { return ''; }
  }, []);

  const dn = (p) => (isAr ? (p.name_ar || p.name_en || p.name) : (p.name_en || p.name_ar || p.name)) || '';

  const fetchProducts = async () => {
    setLoading(true);
    try {
      const r = await apiClient.get('/products?limit=1000');
      const list = r.data?.items || r.data || [];
      const sellable = list.filter(p => Number(p.retail_price ?? p.selling_price ?? 0) > 0);
      setProducts(sellable);
      const init = {};
      sellable.forEach(p => { init[p.id] = true; });
      setSel(init);
    } catch (e) { toast.error(errText(e)); }
    finally { setLoading(false); }
  };
  useEffect(() => { fetchProducts(); }, []);  // eslint-disable-line react-hooks/exhaustive-deps

  // تجميع حسب العائلة بترتيب ظهورها في الكتالوج
  const families = useMemo(() => {
    const map = new Map();
    products.forEach(p => {
      const f = p.family_name || (isAr ? 'أخرى' : 'Autres');
      if (!map.has(f)) map.set(f, []);
      map.get(f).push(p);
    });
    return [...map.entries()];
  }, [products, isAr]);

  const selCount = Object.values(sel).filter(Boolean).length;
  const famSelected = (list) => list.filter(p => sel[p.id]);
  const toggleFam = (list, on) => {
    const next = { ...sel };
    list.forEach(p => { next[p.id] = on; });
    setSel(next);
  };

  const priceOf = (p) => Number(p.retail_price ?? p.selling_price ?? 0);
  const fmt = (v) => new Intl.NumberFormat('fr-FR').format(Math.round(v));
  const fs = FONTS[fontSize];

  return (
    <Layout>
      <div className="space-y-4 animate-fade-in" dir={dir} data-testid="menu-print-page">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <h1 className="text-2xl font-bold flex items-center gap-2">
              <Printer className="h-6 w-6" />{isAr ? 'مصمم المنيو المطبوع' : 'Menu imprimable'}
            </h1>
            <p className="text-sm text-muted-foreground mt-1">
              {isAr ? `حدد المنتجات (${selCount} محدد) ونسّق المنيو ثم اطبع` : `${selCount} articles selectionnes`}
            </p>
          </div>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={fetchProducts} disabled={loading} data-testid="mp-refresh">
              <RefreshCw className={`h-4 w-4 ml-1 ${loading ? 'animate-spin' : ''}`} />{isAr ? 'تحديث' : 'Rafraichir'}
            </Button>
            <Button size="sm" disabled={!selCount} data-testid="mp-print"
              onClick={() => { try { window.print(); } catch (_e) {} }}>
              <Printer className="h-4 w-4 ml-1" />{isAr ? 'طباعة المنيو' : 'Imprimer'}
            </Button>
          </div>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {/* عمود التحكم: التحديد + التنسيق */}
          <div className="space-y-3 print:hidden">
            <Card>
              <CardContent className="p-3 space-y-3">
                <h2 className="font-bold text-sm">{isAr ? 'التنسيق' : 'Mise en page'}</h2>
                <Input value={title} onChange={e => setTitle(e.target.value)}
                  placeholder={isAr ? 'عنوان المنيو (اسم المطعم مثلًا)' : 'Titre du menu'} data-testid="mp-title" />
                <div className="flex flex-wrap items-center gap-3 text-sm">
                  <label className="flex items-center gap-1.5 cursor-pointer">
                    <span className="text-xs font-bold">{isAr ? 'الأعمدة' : 'Colonnes'}</span>
                    <select value={cols} onChange={e => setCols(Number(e.target.value))}
                      className="border rounded h-8 px-2 bg-background" data-testid="mp-cols">
                      <option value={1}>1</option>
                      <option value={2}>2</option>
                    </select>
                  </label>
                  <label className="flex items-center gap-1.5 cursor-pointer">
                    <input type="checkbox" checked={showImg} onChange={e => setShowImg(e.target.checked)} data-testid="mp-show-img" />
                    <span className="text-xs font-bold">{isAr ? 'الصور' : 'Images'}</span>
                  </label>
                  <label className="flex items-center gap-1.5 cursor-pointer">
                    <input type="checkbox" checked={showPrice} onChange={e => setShowPrice(e.target.checked)} data-testid="mp-show-price" />
                    <span className="text-xs font-bold">{isAr ? 'الأسعار' : 'Prix'}</span>
                  </label>
                  <label className="flex items-center gap-1.5 cursor-pointer">
                    <input type="checkbox" checked={frame} onChange={e => setFrame(e.target.checked)} data-testid="mp-frame" />
                    <span className="text-xs font-bold">{isAr ? 'إطار زخرفي' : 'Cadre'}</span>
                  </label>
                  <label className="flex items-center gap-1.5 cursor-pointer">
                    <input type="checkbox" checked={groupSizes} onChange={e => setGroupSizes(e.target.checked)} data-testid="mp-group-sizes" />
                    <span className="text-xs font-bold">{isAr ? 'الأحجام في سطر واحد' : 'Tailles en ligne'}</span>
                  </label>
                  <label className="flex items-center gap-1.5 cursor-pointer">
                    <input type="checkbox" checked={showQr} onChange={e => setShowQr(e.target.checked)} data-testid="mp-show-qr" />
                    <span className="text-xs font-bold">{isAr ? 'رمز QR للمنيو' : 'QR menu'}</span>
                  </label>
                  <label className="flex items-center gap-1.5">
                    <span className="text-xs font-bold">{isAr ? 'الخط' : 'Police'}</span>
                    <select value={fontSize} onChange={e => setFontSize(e.target.value)}
                      className="border rounded h-8 px-2 bg-background" data-testid="mp-font">
                      <option value="sm">{isAr ? 'صغير' : 'Petit'}</option>
                      <option value="md">{isAr ? 'وسط' : 'Moyen'}</option>
                      <option value="lg">{isAr ? 'كبير' : 'Grand'}</option>
                    </select>
                  </label>
                </div>
              </CardContent>
            </Card>

            {families.map(([fam, list]) => {
              const onCount = famSelected(list).length;
              return (
                <Card key={fam}>
                  <CardContent className="p-3 space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <h3 className="font-bold text-sm">{fam} <span className="text-xs text-muted-foreground font-normal">({onCount}/{list.length})</span></h3>
                      <div className="flex gap-1">
                        <Button variant="ghost" size="sm" className="h-7 px-2" onClick={() => toggleFam(list, true)} data-testid={`mp-fam-all-${fam}`}>
                          <CheckSquare className="h-3.5 w-3.5 ml-1" />{isAr ? 'الكل' : 'Tous'}
                        </Button>
                        <Button variant="ghost" size="sm" className="h-7 px-2" onClick={() => toggleFam(list, false)} data-testid={`mp-fam-none-${fam}`}>
                          <Square className="h-3.5 w-3.5 ml-1" />{isAr ? 'لا شيء' : 'Aucun'}
                        </Button>
                      </div>
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-1">
                      {list.map(p => (
                        <label key={p.id} className="flex items-center gap-2 text-sm cursor-pointer rounded px-1.5 py-1 hover:bg-muted/60"
                          data-testid={`mp-prod-${p.id}`}>
                          <input type="checkbox" checked={!!sel[p.id]}
                            onChange={e => setSel(prev => ({ ...prev, [p.id]: e.target.checked }))} />
                          <span className="flex-1 truncate">{dn(p)}</span>
                          <span className="text-xs text-muted-foreground font-mono" dir="ltr">{fmt(priceOf(p))}</span>
                        </label>
                      ))}
                    </div>
                  </CardContent>
                </Card>
              );
            })}
          </div>

          {/* معاينة حية — نفس ما سيُطبع */}
          <div className="print:hidden">
            <p className="text-xs text-muted-foreground mb-1">{isAr ? 'معاينة حية — هذا ما سيُطبع:' : 'Apercu:'}</p>
            <MenuSheet
              isAr={isAr} dir={dir} title={title} cols={cols} showImg={showImg} showPrice={showPrice}
              frame={frame} fs={fs} families={families} famSelected={famSelected} dn={dn} fmt={fmt} priceOf={priceOf}
              groupSizes={groupSizes} showQr={showQr} tenantId={tenantId}
            />
          </div>
        </div>

        {/* منطقة الطبع — مخفية على الشاشة */}
        <div id="menu-sheet-print" className="hidden print:block">
          <style>{`@media print { body * { visibility: hidden; } #menu-sheet-print, #menu-sheet-print * { visibility: visible; } #menu-sheet-print { position: absolute; inset: 0; background: #fff; color: #000; padding: 10mm; } .mp-fam { break-inside: avoid; } }`}</style>
          <MenuSheet
            isAr={isAr} dir={dir} title={title} cols={cols} showImg={showImg} showPrice={showPrice}
            frame={frame} fs={fs} families={families} famSelected={famSelected} dn={dn} fmt={fmt} priceOf={priceOf}
            groupSizes={groupSizes} showQr={showQr} tenantId={tenantId}
            forPrint
          />
        </div>
      </div>
    </Layout>
  );
}

// ورقة المنيو — مشتركة بين المعاينة والطبع
function MenuSheet({ isAr, dir, title, cols, showImg, showPrice, frame, fs, families, famSelected, dn, fmt, priceOf, groupSizes, showQr, tenantId, forPrint }) {
  const anyItem = families.some(([, l]) => famSelected(l).length > 0);
  // p644: تجميع متغيرات الحجم تحت الاسم الأساسي — «بيتزا مارغريت: L 250 · XL 400 · MEGA 550»
  const groupItems = (items) => {
    if (!groupSizes) return items.map(p => ({ base: dn(p), rows: [{ p, size: null }] }));
    const order = [];
    const byBase = new Map();
    items.forEach(p => {
      const nm = dn(p);
      const m = nm.match(SIZE_RE);
      const size = m ? (m[1] || m[2] || m[3]) : null;
      const base = m ? nm.replace(SIZE_RE, '').trim() : nm;
      if (!size) { order.push({ base: nm, rows: [{ p, size: null }] }); return; }
      let g = byBase.get(base);
      if (!g) { g = { base, rows: [] }; byBase.set(base, g); order.push(g); }
      g.rows.push({ p, size });
    });
    order.forEach(g => g.rows.sort((a, b) => (SIZE_ORDER[a.size] ?? 5) - (SIZE_ORDER[b.size] ?? 5)));
    return order;
  };
  return (
    <div dir={dir} data-testid={forPrint ? 'mp-sheet-print' : 'mp-sheet-preview'}
      style={{
        background: '#fff', color: '#111',
        border: frame ? '3px double #8a6d3b' : '1px solid #ddd',
        borderRadius: frame ? 4 : 8,
        padding: frame ? 28 : 20,
        boxShadow: forPrint ? 'none' : '0 2px 12px rgba(0,0,0,.08)',
        fontFamily: '"Segoe UI", Tahoma, sans-serif',
      }}>
      <div style={{ textAlign: 'center', borderBottom: '2px solid #8a6d3b', paddingBottom: 10, marginBottom: 14 }}>
        <div style={{ fontSize: fs + 12, fontWeight: 900, letterSpacing: 1 }}>
          {title.trim() || (isAr ? 'قائمتنا' : 'Notre menu')}
        </div>
        <div style={{ fontSize: fs - 3, color: '#8a6d3b', marginTop: 2 }}>
          {isAr ? '✦ أهلاً وسهلاً بكم ✦' : '✦ Bienvenue ✦'}
        </div>
      </div>
      {!anyItem && (
        <p style={{ textAlign: 'center', color: '#999', fontSize: fs }}>
          {isAr ? 'حدد منتجات من القائمة لبناء منيوك' : 'Selectionnez des articles'}
        </p>
      )}
      <div style={{ display: 'grid', gridTemplateColumns: `repeat(${cols}, 1fr)`, gap: '4px 24px' }}>
        {families.map(([fam, list]) => {
          const items = famSelected(list);
          if (!items.length) return null;
          return (
            <div key={fam} className="mp-fam" style={{ marginBottom: 12 }}>
              <div style={{
                fontSize: fs + 2, fontWeight: 900, color: '#8a6d3b',
                borderBottom: '1px solid #d8c9a3', marginBottom: 6, paddingBottom: 3,
                display: 'flex', alignItems: 'center', gap: 8,
              }}>
                <span style={{ flex: 1 }}>{fam}</span>
                <span style={{ fontSize: fs - 4, fontWeight: 400, color: '#bbb' }}>✦</span>
              </div>
              {groupItems(items).map(g => (
                <div key={g.base} style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 5 }}>
                  {showImg && (g.rows[0].p.image_url) && (
                    <img src={g.rows[0].p.image_url} alt="" crossOrigin="anonymous"
                      style={{ width: fs + 22, height: fs + 22, objectFit: 'cover', borderRadius: '50%', border: '1px solid #ddd', flexShrink: 0 }} />
                  )}
                  <span style={{ fontSize: fs, fontWeight: 600 }}>{g.base}</span>
                  {showPrice && (
                    <>
                      <span style={{ flex: 1, borderBottom: '1px dotted #c9b98d', marginInline: 4, transform: 'translateY(-4px)' }} />
                      <span style={{ fontSize: fs, fontWeight: 900, whiteSpace: 'nowrap' }}>
                        {g.rows.map((r, i) => (
                          <span key={i}>
                            {i > 0 && <span style={{ color: '#c9b98d', fontWeight: 400 }}>{' · '}</span>}
                            {r.size && <span style={{ fontWeight: 600, color: '#8a6d3b' }}>{r.size}{' '}</span>}
                            <span dir="ltr">{fmt(priceOf(r.p))}</span>
                          </span>
                        ))}
                        {' '}{isAr ? 'دج' : 'DA'}
                      </span>
                    </>
                  )}
                </div>
              ))}
            </div>
          );
        })}
      </div>
      {/* p644: رمز QR للمنيو العام أسفل المنيو المطبوع */}
      {showQr && tenantId && anyItem && (
        <div style={{ textAlign: 'center', marginTop: 18, borderTop: '1px solid #d8c9a3', paddingTop: 12 }}>
          <div style={{ display: 'flex', justifyContent: 'center' }}>
            <QRCodeCanvas value={`${window.location.origin}/tv/menu/${tenantId}`} size={86} />
          </div>
          <div style={{ fontSize: fs - 3, color: '#8a6d3b', fontWeight: 700, marginTop: 4 }}>
            {isAr ? 'امسح الرمز لتصفح منيو اليوم المحدَّثة' : 'Scannez pour le menu du jour'}
          </div>
        </div>
      )}
    </div>
  );
}
