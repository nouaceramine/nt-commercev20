/**
 * PurchaseDialogs - All dialog components extracted from PurchasesPage
 * Includes: New Purchase, Pay Debt, New Supplier, Edit Prices, Edit Purchase, View Purchase, Delete Confirm
 */
import { Button } from '../../components/ui/button';
import { Input } from '../../components/ui/input';
import { Label } from '../../components/ui/label';
import { Badge } from '../../components/ui/badge';
import { Textarea } from '../../components/ui/textarea';
import { Checkbox } from '../../components/ui/checkbox';
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '../../components/ui/select';
import {
  Dialog, DialogContent, DialogHeader, DialogTitle,
} from '../../components/ui/dialog';
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '../../components/ui/table';
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '../../components/ui/alert-dialog';
import {
  ShoppingBag, Search, Plus, Minus, Trash2, Package, Truck, Warehouse,
  CreditCard, Banknote, Wallet, Vault, PiggyBank, TrendingUp, TrendingDown, Calculator,
  DollarSign, AlertCircle, PlusCircle, Save, Edit, Image, Check,
  RefreshCw, Percent, Tag, Eye,
} from 'lucide-react';

export default function PurchaseDialogs({
  // New Purchase Dialog
  showNewPurchaseDialog, setShowNewPurchaseDialog, purchaseCode,
  searchQuery, setSearchQuery, searchInputRef, filteredProducts, showFinalProducts, setShowFinalProducts,
  addToCart, suppliers, selectedSupplier, setSelectedSupplier,
  warehouses = [], selectedWarehouse, setSelectedWarehouse,
  setShowNewSupplierDialog, supplierPreviousDebt,
  cart, updatePrice, updateQuantity, setQuantity, removeFromCart, openEditPricesDialog, patchCartItem,
  subtotal, paymentType, setPaymentType, paidAmount, setPaidAmount,
  paymentMethod, setPaymentMethod, notes, setNotes,
  loading, completePurchase,
  // Pay Debt Dialog
  showPayDebtDialog, setShowPayDebtDialog, selectedDebt,
  debtPaymentAmount, setDebtPaymentAmount, paySupplierDebt,
  // New Supplier Dialog
  showNewSupplierDialog, newSupplierData, setNewSupplierData,
  addingSupplier, handleAddSupplier,
  // p620a: Quick Product Dialog
  showQuickProductDialog, setShowQuickProductDialog,
  quickProductData, setQuickProductData,
  productFamilies = [], quickFamId = '', setQuickFamId = null, quickMatches = [], quickExactMatch = null, onPickExistingQuick = null,
  addingQuickProduct, handleQuickAddProduct,
  // p620b: Pay Purchase Dialog
  showPayPurchaseDialog, setShowPayPurchaseDialog, payTargetPurchase,
  payPurchaseAmount, setPayPurchaseAmount, payPurchaseMethod, setPayPurchaseMethod,
  payingPurchase, handlePayPurchase,
  // Edit Prices Dialog
  showEditPricesDialog, setShowEditPricesDialog, editingProduct,
  editPricesData, setEditPricesData, handlePurchasePriceChange,
  handleMarginChange, handleImageUpload, imageInputRef,
  uploadingImage, saveEditedPrices,
  // Edit Purchase Dialog
  showEditPurchaseDialog, setShowEditPurchaseDialog, editingPurchase,
  editPaidAmount, setEditPaidAmount, editNotes, setEditNotes,
  handleUpdatePurchase,
  // View Purchase Dialog
  showViewPurchaseDialog, setShowViewPurchaseDialog, viewingPurchase,
  // Delete Confirm
  showDeleteConfirm, setShowDeleteConfirm, purchaseToDelete,
  deletingPurchase, handleDeletePurchase,
  // Common
  language, isRTL, t, formatDate, getStatusBadge,
}) {
  return (
    <>
      {/* ===== New Purchase Dialog ===== */}
      <Dialog open={showNewPurchaseDialog} onOpenChange={setShowNewPurchaseDialog}>
        <DialogContent className="max-w-6xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <ShoppingBag className="h-5 w-5" />
                {t.newPurchase}
              </div>
              {purchaseCode && (
                <span className="font-mono text-sm bg-muted px-2 py-1 rounded">{purchaseCode}</span>
              )}
            </DialogTitle>
          </DialogHeader>
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 mt-4">
            {/* Products Selection */}
            <div className="space-y-4">
              <div className="flex items-center gap-2">
              <div className="relative flex-1">
                <Search className={`absolute top-1/2 -translate-y-1/2 h-5 w-5 text-muted-foreground ${isRTL ? 'right-3' : 'left-3'}`} />
                <Input
                  ref={searchInputRef}
                  type="text"
                  placeholder={language === 'ar' ? 'البحث بالاسم أو الباركود أو كود المنتج...' : 'Rechercher par nom, code-barres ou code article...'}
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      if (filteredProducts.length > 0) {
                        addToCart(filteredProducts[0]);
                        setSearchQuery('');
                      }
                    }
                  }}
                  className={`h-11 ${isRTL ? 'pr-10' : 'pl-10'}`}
                  autoComplete="off"
                />
              </div>
              {/* p620a: منتج جديد غير موجود بالقائمة — إضافة سريعة دون مغادرة الفاتورة */}
              <Button type="button" variant="outline" size="icon"
                className="h-11 w-11 shrink-0 text-emerald-600 border-emerald-300 hover:bg-emerald-50"
                onClick={() => setShowQuickProductDialog(true)}
                title={language === 'ar' ? 'منتج جديد غير موجود بالقائمة' : 'Nouveau produit hors liste'}
                data-testid="quick-add-product-btn">
                <Plus className="h-5 w-5" />
              </Button>
              </div>
              {/* p556: عرض المكونات فقط افتراضياً — زر لإظهار المنتجات النهائية عند الحاجة */}
              {typeof setShowFinalProducts === 'function' && (
                <button type="button" onClick={() => setShowFinalProducts(!showFinalProducts)}
                  className={`text-xs font-bold px-3 py-1.5 rounded-full border transition-colors ${showFinalProducts ? 'bg-amber-100 border-amber-400 text-amber-800' : 'bg-muted border-border text-muted-foreground'}`}>
                  {language === 'ar'
                    ? (showFinalProducts ? 'عرض: الكل (مكونات + منتجات نهائية)' : 'عرض: المكونات فقط — اضغط لإظهار الكل')
                    : (showFinalProducts ? 'Tout afficher' : 'Ingrédients seulement')}
                </button>
              )}
              <div className="grid grid-cols-2 gap-3 max-h-[400px] overflow-y-auto">
                {filteredProducts.map(product => (  // p175: no slice — every match renders
                  <div key={product.id} onClick={() => addToCart(product)} className="p-3 border rounded-lg cursor-pointer hover:bg-muted/50 transition-colors">
                    <p className="font-medium text-sm line-clamp-1">{language === 'ar' ? product.name_ar : product.name_en}</p>
                    {product.article_code && <p className="text-xs font-mono text-blue-600">{product.article_code}</p>}
                    <p className="text-xs text-muted-foreground mt-1">{(product.purchase_price || product.price || 0).toFixed(2)} {t.currency}</p>
                    <p className="text-xs text-muted-foreground">{t.quantity}: {product.quantity}</p>
                  </div>
                ))}
              </div>
            </div>
            {/* Cart & Payment */}
            <div className="space-y-4">
              <div>
                <div className="flex items-center justify-between mb-1">
                  <Label>{t.selectSupplier}</Label>
                  <Button type="button" variant="outline" size="sm" onClick={() => setShowNewSupplierDialog(true)} className="gap-1 h-7">
                    <Plus className="h-3 w-3" />{language === 'ar' ? 'مورد جديد' : 'Nouveau'}
                  </Button>
                </div>
                <Select value={selectedSupplier || ''} onValueChange={setSelectedSupplier}>
                  <SelectTrigger><Truck className="h-4 w-4 me-2" /><SelectValue placeholder={t.selectSupplier} /></SelectTrigger>
                  <SelectContent>{suppliers.map(s => (<SelectItem key={s.id} value={s.id}>{s.name}</SelectItem>))}</SelectContent>
                </Select>
                {selectedSupplier && supplierPreviousDebt > 0 && (
                  <p className="text-xs text-red-500 mt-1 flex items-center gap-1">
                    <AlertCircle className="h-3 w-3" />
                    {language === 'ar' ? `دين سابق: ${supplierPreviousDebt.toFixed(2)} ${t.currency}` : `Dette précédente: ${supplierPreviousDebt.toFixed(2)} ${t.currency}`}
                  </p>
                )}
                {warehouses.length > 0 && (
                  <div className="mt-2">
                    <Select value={selectedWarehouse || ''} onValueChange={setSelectedWarehouse}>
                      <SelectTrigger className="h-8 text-xs" data-testid="warehouse-select">
                        <Warehouse className="h-3.5 w-3.5 me-2" />
                        <SelectValue placeholder={language === 'ar' ? 'المخزن (اختياري)' : 'Entrepôt (optionnel)'} />
                      </SelectTrigger>
                      <SelectContent>
                        {warehouses.map(w => (<SelectItem key={w.id} value={w.id}>{w.name}</SelectItem>))}
                      </SelectContent>
                    </Select>
                  </div>
                )}
              </div>
              <div className="border rounded-lg max-h-[380px] overflow-y-auto divide-y" data-testid="purchase-cart-list">
                {cart.length === 0 ? (
                  <p className="text-center text-muted-foreground py-8">{t.emptyCart}</p>
                ) : (
                  cart.map(item => (
                    <div key={item.product_id} className={`px-2 py-1.5 ${item.updatePrices ? 'bg-green-50' : ''}`}>
                    <div className="flex items-center gap-2">
                      {item.productImage ? (<img src={item.productImage} alt="" className="w-8 h-8 rounded object-cover shrink-0" />) : (
                        <div className="w-8 h-8 rounded bg-muted flex items-center justify-center shrink-0"><Package className="h-4 w-4 text-muted-foreground" /></div>
                      )}
                      <div className="flex-1 min-w-0">
                        <p className="font-medium text-xs truncate">{item.product_name}</p>
                        <div className="flex items-center gap-1">
                          {item.updatePrices && (<Badge variant="outline" className="text-[10px] px-1 py-0 bg-green-100 text-green-700"><RefreshCw className="h-2.5 w-2.5 me-0.5" />{language === 'ar' ? 'تحديث' : 'MàJ'}</Badge>)}
                          {item.originalPurchasePrice !== item.unit_price && (<span className="text-[10px] text-amber-600">{language === 'ar' ? 'القديم:' : 'Anc.:'} {item.originalPurchasePrice.toFixed(2)}</span>)}
                        </div>
                      </div>
                      {/* p579: إدخال حر — يقبل الفاصلة العشرية (16.6 أو 16,6) والتأكيد عند الخروج/Enter */}
                      <Input key={`p-${item.product_id}-${item.unit_price}`} type="text" inputMode="decimal" defaultValue={item.unit_price}
                        onBlur={(e) => { const v = parseFloat(String(e.target.value).replace(',', '.')); updatePrice(item.product_id, isFinite(v) && v >= 0 ? v : 0); }}
                        onKeyDown={(e) => { if (e.key === 'Enter') e.target.blur(); }}
                        className="w-20 h-7 text-center text-xs shrink-0" data-testid={`price-${item.product_id}`} />
                      <Button variant="ghost" size="icon" className="h-6 w-6 text-blue-600 hover:bg-blue-50 shrink-0" onClick={() => openEditPricesDialog(item)}><Edit className="h-3 w-3" /></Button>
                      <div className="flex items-center gap-0.5 shrink-0">
                        <Button variant="outline" size="icon" className="h-6 w-6" onClick={() => updateQuantity(item.product_id, -1)}><Minus className="h-3 w-3" /></Button>
                        <Input key={`q-${item.product_id}-${item.quantity}`} type="text" inputMode="decimal" defaultValue={item.quantity}
                          onBlur={(e) => { const v = parseFloat(String(e.target.value).replace(',', '.')); (setQuantity || ((pid, q) => updateQuantity(pid, q - item.quantity)))(item.product_id, isFinite(v) && v > 0 ? v : 1); }}
                          onKeyDown={(e) => { if (e.key === 'Enter') e.target.blur(); }}
                          className="w-16 h-7 text-center text-xs font-medium" data-testid={`qty-${item.product_id}`} />
                        <Button variant="outline" size="icon" className="h-6 w-6" onClick={() => updateQuantity(item.product_id, 1)}><Plus className="h-3 w-3" /></Button>
                      </div>
                      <span className="w-16 text-center text-xs font-semibold shrink-0">{item.total.toFixed(2)}</span>
                      <Button variant="ghost" size="icon" className="h-6 w-6 text-red-500 shrink-0" onClick={() => removeFromCart(item.product_id)}><Trash2 className="h-3.5 w-3.5" /></Button>
                    </div>
                    {/* p168: سعر البيع المباشر + تاريخ انتهاء الدفعة */}
                    <div className="flex items-center gap-2 mt-1 ps-10">
                      <span className="text-[10px] text-muted-foreground shrink-0">{language === 'ar' ? 'سعر البيع' : 'Prix vente'}</span>
                      <Input type="number" min="0" step="0.01" value={item.newRetailPrice || ''} onChange={(e) => patchCartItem(item.product_id, { newRetailPrice: parseFloat(e.target.value) || 0 })} className="w-20 h-7 text-center text-xs shrink-0" data-testid={`retail-price-${item.product_id}`} />
                      <span className="text-[10px] text-muted-foreground shrink-0">{language === 'ar' ? 'ينتهي في' : 'Expire'}</span>
                      <Input type="date" value={item.expiryDate || ''} onChange={(e) => patchCartItem(item.product_id, { expiryDate: e.target.value })} className="w-32 h-7 text-xs shrink-0" data-testid={`expiry-date-${item.product_id}`} />
                    </div>
                    </div>
                  ))
                )}
              </div>
              <div className="p-2.5 bg-muted/30 rounded-lg space-y-2.5">
                <div className="flex justify-between text-base font-bold"><span>{t.total}</span><span>{subtotal.toFixed(2)} {t.currency}</span></div>
                <div className="flex items-center gap-2">
                  <Label className="text-xs shrink-0">{language === 'ar' ? 'نوع الدفع' : 'Type de paiement'}</Label>
                  <div className="grid grid-cols-3 gap-1.5 flex-1">
                    <Button type="button" variant={paymentType === 'cash' ? 'default' : 'outline'} size="sm" onClick={() => setPaymentType('cash')} className="h-8 text-xs gap-1"><Banknote className="h-3.5 w-3.5" />{language === 'ar' ? 'نقداً' : 'Comptant'}</Button>
                    <Button type="button" variant={paymentType === 'credit' ? 'default' : 'outline'} size="sm" onClick={() => setPaymentType('credit')} className="h-8 text-xs gap-1 border-red-200"><CreditCard className="h-3.5 w-3.5" />{language === 'ar' ? 'دين' : 'Crédit'}</Button>
                    <Button type="button" variant={paymentType === 'partial' ? 'default' : 'outline'} size="sm" onClick={() => setPaymentType('partial')} className="h-8 text-xs gap-1 border-amber-200"><Calculator className="h-3.5 w-3.5" />{language === 'ar' ? 'جزئي' : 'Partiel'}</Button>
                  </div>
                </div>
                {paymentType === 'partial' && (<div className="flex items-center gap-2"><Label className="text-xs shrink-0">{t.paidAmount}</Label><Input type="number" value={paidAmount} onChange={(e) => setPaidAmount(Math.min(parseFloat(e.target.value) || 0, subtotal))} className="h-8 text-xs" max={subtotal} /></div>)}
                {paymentType !== 'cash' && (<div className="flex justify-between text-red-600 text-xs font-semibold p-1.5 bg-red-50 rounded"><span>{language === 'ar' ? 'سيُسجل كدين' : 'Sera enregistré comme dette'}</span><span>{(subtotal - paidAmount).toFixed(2)} {t.currency}</span></div>)}
                {(paymentType === 'cash' || paymentType === 'partial') && (
                  <div className="flex items-center gap-2">
                    <Label className="text-xs shrink-0">{t.paymentMethod}</Label>
                    <div className="grid grid-cols-5 gap-1.5 flex-1" data-testid="purchase-payment-source">
                      <Button type="button" variant={paymentMethod === 'cash' ? 'default' : 'outline'} size="sm" onClick={() => setPaymentMethod('cash')} className="h-8 text-xs px-1"><Banknote className="h-3.5 w-3.5 me-1" />{t.cash}</Button>
                      <Button type="button" variant={paymentMethod === 'bank' ? 'default' : 'outline'} size="sm" onClick={() => setPaymentMethod('bank')} className="h-8 text-xs px-1"><CreditCard className="h-3.5 w-3.5 me-1" />{t.bank}</Button>
                      <Button type="button" variant={paymentMethod === 'wallet' ? 'default' : 'outline'} size="sm" onClick={() => setPaymentMethod('wallet')} className="h-8 text-xs px-1"><Wallet className="h-3.5 w-3.5 me-1" />{t.wallet}</Button>
                      <Button type="button" variant={paymentMethod === 'safe' ? 'default' : 'outline'} size="sm" onClick={() => setPaymentMethod('safe')} className="h-8 text-xs px-1" data-testid="pay-source-safe"><Vault className="h-3.5 w-3.5 me-1" />{t.safe}</Button>
                      <Button type="button" variant={paymentMethod === 'personal' ? 'default' : 'outline'} size="sm" onClick={() => setPaymentMethod('personal')} className="h-8 text-xs px-1" data-testid="pay-source-personal"><PiggyBank className="h-3.5 w-3.5 me-1" />{t.personalMoney}</Button>
                    </div>
                  </div>
                )}
                {paymentMethod === 'personal' && paymentType !== 'credit' && (
                  <div className="text-xs text-muted-foreground p-1.5 bg-muted/40 rounded" data-testid="personal-money-hint">
                    {language === 'ar' ? 'مال خاص: سيُخصم من رصيد المال الخاص ولن تتأثر صناديق الشركة' : 'Argent personnel : débité du solde personnel, caisses inchangées'}
                  </div>
                )}
                <Textarea value={notes} onChange={(e) => setNotes(e.target.value)} placeholder={language === 'ar' ? 'ملاحظات...' : 'Notes...'} className="min-h-0 h-8 text-xs resize-none" rows={1} />
              </div>
              <div className="flex gap-2">
                <Button variant="outline" onClick={() => completePurchase(true)} disabled={loading || cart.length === 0 || !selectedSupplier} className="flex-1 h-9 text-xs gap-1"
                  title={language === 'ar' ? 'تسجيل بدون تعديل المخزون' : 'Sans modifier le stock'}
                  data-testid="save-draft-btn">
                  <Save className="h-3.5 w-3.5" />{language === 'ar' ? 'حفظ الفاتورة فقط' : 'Enregistrer seulement'}
                </Button>
                <Button onClick={() => completePurchase(false)} disabled={loading || cart.length === 0 || !selectedSupplier} className={`flex-1 h-9 text-xs gap-1 ${paymentType === 'credit' ? 'bg-red-600 hover:bg-red-700' : ''}`}
                  data-testid="confirm-purchase-btn">
                  <Check className="h-3.5 w-3.5" />{loading ? t.loading : (paymentType === 'credit' ? (language === 'ar' ? 'تسجيل شراء بالدين' : 'Enregistrer achat à crédit') : (language === 'ar' ? 'تأكيد المخزون' : 'Confirmer le stock'))}
                </Button>
              </div>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* ===== Pay Debt Dialog ===== */}
      <Dialog open={showPayDebtDialog} onOpenChange={setShowPayDebtDialog}>
        <DialogContent>
          <DialogHeader><DialogTitle className="flex items-center gap-2"><DollarSign className="h-5 w-5" />{language === 'ar' ? 'تسديد دين المورد' : 'Payer dette fournisseur'}</DialogTitle></DialogHeader>
          {selectedDebt && (
            <div className="space-y-4 mt-4">
              <div className="p-4 bg-muted/30 rounded-lg">
                <div className="flex items-center gap-3 mb-3"><Truck className="h-6 w-6 text-muted-foreground" /><div><p className="font-semibold">{selectedDebt.supplier_name}</p><p className="text-sm text-muted-foreground">{selectedDebt.purchases.length} {language === 'ar' ? 'فاتورة' : 'factures'}</p></div></div>
                <div className="flex justify-between text-lg"><span>{language === 'ar' ? 'إجمالي الدين' : 'Total dette'}</span><span className="font-bold text-red-600">{selectedDebt.total_debt.toFixed(2)} {t.currency}</span></div>
              </div>
              <div><Label>{language === 'ar' ? 'المبلغ المدفوع' : 'Montant à payer'}</Label><Input type="number" value={debtPaymentAmount} onChange={(e) => setDebtPaymentAmount(Math.min(parseFloat(e.target.value) || 0, selectedDebt.total_debt))} className="mt-1" max={selectedDebt.total_debt} /></div>
              <div><Label>{t.paymentMethod}</Label>
                <div className="grid grid-cols-5 gap-1.5 mt-2" data-testid="debt-payment-source">
                  <Button type="button" variant={paymentMethod === 'cash' ? 'default' : 'outline'} size="sm" onClick={() => setPaymentMethod('cash')} className="h-8 text-xs px-1"><Banknote className="h-3.5 w-3.5 me-1" />{t.cash}</Button>
                  <Button type="button" variant={paymentMethod === 'bank' ? 'default' : 'outline'} size="sm" onClick={() => setPaymentMethod('bank')} className="h-8 text-xs px-1"><CreditCard className="h-3.5 w-3.5 me-1" />{t.bank}</Button>
                  <Button type="button" variant={paymentMethod === 'wallet' ? 'default' : 'outline'} size="sm" onClick={() => setPaymentMethod('wallet')} className="h-8 text-xs px-1"><Wallet className="h-3.5 w-3.5 me-1" />{t.wallet}</Button>
                  <Button type="button" variant={paymentMethod === 'safe' ? 'default' : 'outline'} size="sm" onClick={() => setPaymentMethod('safe')} className="h-8 text-xs px-1"><Vault className="h-3.5 w-3.5 me-1" />{t.safe}</Button>
                  <Button type="button" variant={paymentMethod === 'personal' ? 'default' : 'outline'} size="sm" onClick={() => setPaymentMethod('personal')} className="h-8 text-xs px-1"><PiggyBank className="h-3.5 w-3.5 me-1" />{t.personalMoney}</Button>
                </div>
              </div>
              {debtPaymentAmount < selectedDebt.total_debt && (<div className="p-3 bg-amber-50 border border-amber-200 rounded-lg text-amber-700 text-sm">{language === 'ar' ? 'سيتبقى' : 'Restera'}: {(selectedDebt.total_debt - debtPaymentAmount).toFixed(2)} {t.currency}</div>)}
              <Button onClick={paySupplierDebt} disabled={loading || debtPaymentAmount <= 0} className="w-full">{loading ? t.loading : (language === 'ar' ? 'تأكيد الدفع' : 'Confirmer le paiement')}</Button>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* ===== New Supplier Dialog ===== */}
      <Dialog open={showNewSupplierDialog} onOpenChange={setShowNewSupplierDialog}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>{language === 'ar' ? 'إضافة مورد جديد' : 'Ajouter un fournisseur'}</DialogTitle></DialogHeader>
          <div className="space-y-4 py-4">
            <div className="space-y-2"><Label>{language === 'ar' ? 'اسم المورد *' : 'Nom du fournisseur *'}</Label><Input value={newSupplierData.name} onChange={(e) => setNewSupplierData(prev => ({ ...prev, name: e.target.value }))} /></div>
            <div className="space-y-2"><Label>{language === 'ar' ? 'رقم الهاتف' : 'Téléphone'}</Label><Input value={newSupplierData.phone} onChange={(e) => setNewSupplierData(prev => ({ ...prev, phone: e.target.value }))} placeholder="0555 123 456" /></div>
            <div className="space-y-2"><Label>{language === 'ar' ? 'البريد الإلكتروني' : 'Email'}</Label><Input type="email" value={newSupplierData.email} onChange={(e) => setNewSupplierData(prev => ({ ...prev, email: e.target.value }))} /></div>
            <div className="space-y-2"><Label>{language === 'ar' ? 'العنوان' : 'Adresse'}</Label><Input value={newSupplierData.address} onChange={(e) => setNewSupplierData(prev => ({ ...prev, address: e.target.value }))} /></div>
            <div className="flex gap-2 pt-2">
              <Button variant="outline" className="flex-1" onClick={() => { setShowNewSupplierDialog(false); setNewSupplierData({ name: '', phone: '', email: '', address: '' }); }}>{language === 'ar' ? 'إلغاء' : 'Annuler'}</Button>
              <Button variant="outline" onClick={() => handleAddSupplier(true)} disabled={addingSupplier || !newSupplierData.name.trim()} className="gap-2"><PlusCircle className="h-4 w-4" />{language === 'ar' ? 'حفظ وإنشاء جديد' : 'Enregistrer et créer nouveau'}</Button>
              <Button onClick={() => handleAddSupplier(false)} disabled={addingSupplier || !newSupplierData.name.trim()} className="gap-2"><Save className="h-4 w-4" />{addingSupplier ? '...' : (language === 'ar' ? 'حفظ' : 'Enregistrer')}</Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* ===== Edit Prices Dialog ===== */}
      <Dialog open={showEditPricesDialog} onOpenChange={setShowEditPricesDialog}>
        <DialogContent className="max-w-lg">
          <DialogHeader><DialogTitle className="flex items-center gap-2"><Tag className="h-5 w-5 text-blue-600" />{language === 'ar' ? 'تعديل أسعار المنتج' : 'Modifier les prix du produit'}</DialogTitle></DialogHeader>
          {editingProduct && (
            <div className="space-y-6 mt-4">
              <div className="flex items-center gap-4 p-4 bg-muted/50 rounded-lg">
                <div className="relative">
                  {editPricesData.imagePreview ? (<img src={editPricesData.imagePreview} alt="" className="w-20 h-20 rounded-lg object-cover" />) : (<div className="w-20 h-20 rounded-lg bg-muted flex items-center justify-center"><Package className="h-8 w-8 text-muted-foreground" /></div>)}
                  <Button type="button" variant="secondary" size="icon" className="absolute -bottom-2 -end-2 h-8 w-8 rounded-full shadow-lg" onClick={() => imageInputRef.current?.click()}><Image className="h-4 w-4" /></Button>
                  <input ref={imageInputRef} type="file" accept="image/*" onChange={handleImageUpload} className="hidden" />
                </div>
                <div className="flex-1"><h3 className="font-semibold text-lg">{editingProduct.product_name}</h3><p className="text-sm text-muted-foreground">{language === 'ar' ? 'سعر الشراء القديم:' : 'Ancien prix:'} {editingProduct.originalPurchasePrice?.toFixed(2)} {t.currency}</p></div>
              </div>
              <div className="space-y-2">
                <Label className="flex items-center gap-2"><DollarSign className="h-4 w-4 text-green-600" />{language === 'ar' ? 'سعر الشراء الجديد' : 'Nouveau prix d\'achat'}</Label>
                <Input type="number" value={editPricesData.newPurchasePrice} onChange={(e) => handlePurchasePriceChange(parseFloat(e.target.value) || 0)} className="text-lg h-12" />
                {editingProduct.originalPurchasePrice !== editPricesData.newPurchasePrice && editingProduct.originalPurchasePrice > 0 && (
                  <Badge className={editPricesData.newPurchasePrice > editingProduct.originalPurchasePrice ? 'bg-red-100 text-red-700' : 'bg-green-100 text-green-700'}>
                    {editPricesData.newPurchasePrice > editingProduct.originalPurchasePrice ? <TrendingUp className="h-3 w-3 me-1" /> : <TrendingDown className="h-3 w-3 me-1" />}
                    {((editPricesData.newPurchasePrice - editingProduct.originalPurchasePrice) / editingProduct.originalPurchasePrice * 100).toFixed(1)}%
                  </Badge>
                )}
              </div>
              <div className="space-y-2">
                <div className="flex items-center justify-between"><Label className="flex items-center gap-2"><Percent className="h-4 w-4 text-amber-600" />{language === 'ar' ? 'هامش الربح' : 'Marge'}</Label><Badge variant="outline" className="text-lg px-3">{editPricesData.margin}%</Badge></div>
                <div className="flex gap-2">{[10, 20, 30, 40, 50].map(m => (<Button key={m} type="button" variant={editPricesData.margin === m ? 'default' : 'outline'} size="sm" onClick={() => handleMarginChange(m)} className="flex-1">{m}%</Button>))}</div>
              </div>
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-2"><Label>{language === 'ar' ? 'سعر الجملة' : 'Prix de gros'}</Label><Input type="number" value={editPricesData.wholesalePrice} onChange={(e) => setEditPricesData(prev => ({ ...prev, wholesalePrice: parseFloat(e.target.value) || 0 }))} className="bg-blue-50 border-blue-200" /><p className="text-xs text-muted-foreground">{language === 'ar' ? 'القديم:' : 'Ancien:'} {editingProduct.wholesalePrice?.toFixed(2)}</p></div>
                <div className="space-y-2"><Label>{language === 'ar' ? 'سعر التجزئة' : 'Prix de détail'}</Label><Input type="number" value={editPricesData.retailPrice} onChange={(e) => setEditPricesData(prev => ({ ...prev, retailPrice: parseFloat(e.target.value) || 0 }))} className="bg-green-50 border-green-200" /><p className="text-xs text-muted-foreground">{language === 'ar' ? 'القديم:' : 'Ancien:'} {editingProduct.retailPrice?.toFixed(2)}</p></div>
              </div>
              <div className="flex items-center space-x-2 p-4 bg-amber-50 border border-amber-200 rounded-lg">
                <Checkbox id="updateProductPrices" checked={editPricesData.updateProductPrices} onCheckedChange={(checked) => setEditPricesData(prev => ({ ...prev, updateProductPrices: checked }))} />
                <Label htmlFor="updateProductPrices" className="cursor-pointer flex-1"><span className="font-medium text-amber-800">{language === 'ar' ? 'تحديث أسعار المنتج في النظام' : 'Mettre à jour les prix'}</span><p className="text-xs text-amber-600 mt-1">{language === 'ar' ? 'سيتم حفظ الأسعار الجديدة' : 'Les nouveaux prix seront enregistrés'}</p></Label>
              </div>
              <div className="flex gap-2">
                <Button variant="outline" onClick={() => setShowEditPricesDialog(false)} className="flex-1">{language === 'ar' ? 'إلغاء' : 'Annuler'}</Button>
                <Button onClick={saveEditedPrices} disabled={uploadingImage} className="flex-1 gap-2">{uploadingImage ? <RefreshCw className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />}{language === 'ar' ? 'حفظ التغييرات' : 'Enregistrer'}</Button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* ===== Edit Purchase Dialog ===== */}
      <Dialog open={showEditPurchaseDialog} onOpenChange={setShowEditPurchaseDialog}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle className="flex items-center gap-2"><Edit className="h-5 w-5 text-amber-600" />{language === 'ar' ? 'تعديل المشتريات' : 'Modifier l\'achat'}</DialogTitle></DialogHeader>
          {editingPurchase && (
            <div className="space-y-4 py-4">
              <div className="p-4 bg-muted/50 rounded-lg space-y-2">
                <div className="flex justify-between"><span className="text-muted-foreground">{language === 'ar' ? 'رقم الفاتورة:' : 'N° Facture:'}</span><span className="font-medium">{editingPurchase.invoice_number}</span></div>
                <div className="flex justify-between"><span className="text-muted-foreground">{language === 'ar' ? 'المورد:' : 'Fournisseur:'}</span><span className="font-medium">{editingPurchase.supplier_name}</span></div>
                <div className="flex justify-between"><span className="text-muted-foreground">{language === 'ar' ? 'الإجمالي:' : 'Total:'}</span><span className="font-bold text-lg">{editingPurchase.total.toFixed(2)} {t.currency}</span></div>
              </div>
              <div className="space-y-2"><Label>{language === 'ar' ? 'المبلغ المدفوع' : 'Montant payé'}</Label><Input type="number" value={editPaidAmount} onChange={(e) => setEditPaidAmount(Math.min(parseFloat(e.target.value) || 0, editingPurchase.total))} max={editingPurchase.total} className="text-lg" />{editPaidAmount < editingPurchase.total && (<p className="text-sm text-red-500">{language === 'ar' ? 'المتبقي:' : 'Restant:'} {(editingPurchase.total - editPaidAmount).toFixed(2)} {t.currency}</p>)}</div>
              <div className="space-y-2"><Label>{language === 'ar' ? 'ملاحظات' : 'Notes'}</Label><Textarea value={editNotes} onChange={(e) => setEditNotes(e.target.value)} rows={3} /></div>
              <div className="flex gap-2 pt-4">
                <Button variant="outline" onClick={() => setShowEditPurchaseDialog(false)} className="flex-1">{language === 'ar' ? 'إلغاء' : 'Annuler'}</Button>
                <Button onClick={handleUpdatePurchase} disabled={loading} className="flex-1 gap-2">{loading ? <RefreshCw className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />}{language === 'ar' ? 'حفظ التغييرات' : 'Enregistrer'}</Button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* ===== View Purchase Details Dialog ===== */}
      <Dialog open={showViewPurchaseDialog} onOpenChange={setShowViewPurchaseDialog}>
        <DialogContent className="max-w-2xl">
          <DialogHeader><DialogTitle className="flex items-center gap-2"><Eye className="h-5 w-5 text-blue-600" />{language === 'ar' ? 'تفاصيل المشتريات' : 'Détails de l\'achat'}</DialogTitle></DialogHeader>
          {viewingPurchase && (
            <div className="space-y-4 py-4">
              <div className="grid grid-cols-2 gap-4 p-4 bg-muted/50 rounded-lg">
                <div><p className="text-sm text-muted-foreground">{language === 'ar' ? 'رقم الفاتورة' : 'N° Facture'}</p><p className="font-medium">{viewingPurchase.invoice_number}</p></div>
                <div><p className="text-sm text-muted-foreground">{language === 'ar' ? 'المورد' : 'Fournisseur'}</p><p className="font-medium">{viewingPurchase.supplier_name}</p></div>
                <div><p className="text-sm text-muted-foreground">{language === 'ar' ? 'التاريخ' : 'Date'}</p><p className="font-medium">{formatDate(viewingPurchase.created_at)}</p></div>
                <div><p className="text-sm text-muted-foreground">{language === 'ar' ? 'الحالة' : 'Statut'}</p>{getStatusBadge(viewingPurchase.status)}</div>
              </div>
              <div className="border rounded-lg overflow-hidden">
                <Table>
                  <TableHeader><TableRow className="bg-muted/50"><TableHead>{language === 'ar' ? 'المنتج' : 'Produit'}</TableHead><TableHead className="text-center">{language === 'ar' ? 'الكمية' : 'Qté'}</TableHead><TableHead className="text-center">{language === 'ar' ? 'السعر' : 'Prix'}</TableHead><TableHead className="text-center">{language === 'ar' ? 'المجموع' : 'Total'}</TableHead></TableRow></TableHeader>
                  <TableBody>
                    {viewingPurchase.items?.map((item, index) => (
                      <TableRow key={`vi-${item.product_id || index}`}><TableCell className="font-medium">{item.product_name}</TableCell><TableCell className="text-center">{item.quantity}</TableCell><TableCell className="text-center">{item.unit_price?.toFixed(2)} {t.currency}</TableCell><TableCell className="text-center font-semibold">{item.total?.toFixed(2)} {t.currency}</TableCell></TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
              <div className="space-y-2 p-4 bg-muted/50 rounded-lg">
                <div className="flex justify-between text-lg"><span>{language === 'ar' ? 'الإجمالي:' : 'Total:'}</span><span className="font-bold">{viewingPurchase.total.toFixed(2)} {t.currency}</span></div>
                <div className="flex justify-between text-emerald-600"><span>{language === 'ar' ? 'المدفوع:' : 'Payé:'}</span><span className="font-semibold">{viewingPurchase.paid_amount.toFixed(2)} {t.currency}</span></div>
                {viewingPurchase.remaining > 0 && (<div className="flex justify-between text-red-600"><span>{language === 'ar' ? 'المتبقي:' : 'Restant:'}</span><span className="font-semibold">{viewingPurchase.remaining.toFixed(2)} {t.currency}</span></div>)}
              </div>
              {viewingPurchase.notes && (<div className="p-3 bg-amber-50 border border-amber-200 rounded-lg"><p className="text-sm text-amber-800">{viewingPurchase.notes}</p></div>)}
              <Button variant="outline" onClick={() => setShowViewPurchaseDialog(false)} className="w-full">{language === 'ar' ? 'إغلاق' : 'Fermer'}</Button>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* ===== Delete Confirmation ===== */}
      <AlertDialog open={showDeleteConfirm} onOpenChange={setShowDeleteConfirm}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle className="flex items-center gap-2 text-red-600"><Trash2 className="h-5 w-5" />{language === 'ar' ? 'تأكيد الحذف' : 'Confirmer la suppression'}</AlertDialogTitle>
            <AlertDialogDescription>{language === 'ar' ? `هل أنت متأكد من حذف فاتورة الشراء رقم ${purchaseToDelete?.invoice_number}؟` : `Supprimer l'achat N° ${purchaseToDelete?.invoice_number}?`}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{language === 'ar' ? 'إلغاء' : 'Annuler'}</AlertDialogCancel>
            <AlertDialogAction onClick={handleDeletePurchase} disabled={deletingPurchase} className="bg-red-600 hover:bg-red-700">
              {deletingPurchase ? <RefreshCw className="h-4 w-4 animate-spin me-2" /> : <Trash2 className="h-4 w-4 me-2" />}{language === 'ar' ? 'حذف' : 'Supprimer'}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      {/* ===== p620a: Quick Product Dialog — منتج غير موجود بالقائمة ===== */}
      <Dialog open={showQuickProductDialog} onOpenChange={setShowQuickProductDialog}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Package className="h-5 w-5 text-emerald-600" />
              {language === 'ar' ? 'منتج جديد غير موجود بالقائمة' : 'Nouveau produit hors liste'}
            </DialogTitle>
          </DialogHeader>
          <div className="space-y-4 mt-2">
            <div>
              <Label>{language === 'ar' ? 'اسم المنتج' : 'Nom du produit'} *</Label>
              <Input
                value={quickProductData.name}
                onChange={(e) => setQuickProductData({ ...quickProductData, name: e.target.value })}
                placeholder={language === 'ar' ? 'مثال: علبة طماطم 800غ' : 'Ex: Boîte tomate 800g'}
                data-testid="quick-product-name"
                autoFocus
              />
            </div>
            <div>
              <Label>{language === 'ar' ? 'العائلة (اختياري — لتنظيم المخزون)' : 'Famille'}</Label>
              {setQuickFamId && (
                <select value={quickFamId} onChange={(e) => setQuickFamId(e.target.value)} className="mt-1 w-full h-10 rounded-md border bg-background px-2 text-sm" data-testid="quick-product-family">
                  <option value="">{language === 'ar' ? '— بدون عائلة —' : '— Sans famille —'}</option>
                  {(productFamilies || []).map(f => <option key={f.id} value={f.id}>{f.name_ar || f.name_en || f.name}</option>)}
                </select>
              )}
            </div>
            <div>
              <Label className="font-bold text-primary">{language === 'ar' ? 'سعر الوحدة الواحدة بالدج (وليس سعر الكرتون كله!)' : "Prix d'achat unitaire (DA)"}</Label>
              <Input
                type="number" min="0" step="any"
                value={quickProductData.purchase_price}
                onChange={(e) => setQuickProductData({ ...quickProductData, purchase_price: e.target.value })}
                placeholder="0"
                data-testid="quick-product-price"
              />
              {Number(quickProductData.purchase_price) >= 200 && (
                <p className="text-[11px] text-amber-700 font-bold mt-1" data-testid="quick-product-big-price-warn">
                  {language === 'ar' ? 'تنبيه: مبلغ كبير — إن كان سعر كرتون فيه عدة وحدات، أدخل سعر الوحدة الواحدة هنا ثم اكتب عدد الوحدات في كمية السلة.' : 'Attention au prix unitaire'}
                </p>
              )}
            </div>
            {quickMatches && quickMatches.length > 0 && (
              <div className="rounded-lg border border-amber-300 bg-amber-50 p-2.5 space-y-1.5 text-xs" data-testid="quick-product-matches">
                <p className="font-bold text-amber-800">{language === 'ar' ? 'وجدنا أصنافًا موجودة مسبقًا بأسماء قريبة — اختر منها بدل إنشاء منتج جديد:' : 'Produits similaires existants :'}</p>
                {quickMatches.map(pm => (
                  <div key={pm.id} className="flex items-center justify-between gap-2 border-t border-amber-200 pt-1.5">
                    <span className="font-bold">{pm.name_ar || pm.name} {pm.family_name ? <span className="text-muted-foreground font-normal">({pm.family_name})</span> : ''} — {pm.purchase_price || 0} دج</span>
                    {onPickExistingQuick && (
                      <Button type="button" size="sm" variant="outline" className="h-7 text-[11px] bg-white" onClick={() => onPickExistingQuick(pm)} data-testid={`quick-use-existing-${pm.id}`}>
                        {language === 'ar' ? 'استخدم الموجود' : 'Utiliser'}
                      </Button>
                    )}
                  </div>
                ))}
              </div>
            )}
            {quickExactMatch && (
              <p className="text-xs font-bold text-red-600" data-testid="quick-product-exact-error">
                {language === 'ar' ? `منتج بنفس الاسم موجود مسبقًا — لا يمكن تكراره. استخدم الموجود أعلاه.` : 'Nom déjà existant'}
              </p>
            )}
            <p className="text-xs text-muted-foreground">
              {language === 'ar'
                ? 'يُسجَّل كمكوّن شراء (سعر بيع 0) ويُدرج مباشرة في الفاتورة الحالية — يمكنك إكمال تفاصيله لاحقًا من صفحة المنتجات.'
                : 'Créé comme ingrédient (prix de vente 0) et inséré dans la facture — détails plus tard depuis la page Produits.'}
            </p>
            <Button onClick={handleQuickAddProduct} disabled={addingQuickProduct || !!quickExactMatch} className="w-full"
              data-testid="quick-product-submit">
              {addingQuickProduct
                ? <RefreshCw className="h-4 w-4 animate-spin me-2" />
                : <Plus className="h-4 w-4 me-2" />}
              {language === 'ar' ? 'إضافة وإدراج في الفاتورة' : 'Ajouter et insérer'}
            </Button>
          </div>
        </DialogContent>
      </Dialog>

      {/* ===== p620b: Pay Purchase Dialog — تسجيل دفعة على فاتورة ===== */}
      <Dialog open={showPayPurchaseDialog} onOpenChange={setShowPayPurchaseDialog}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Banknote className="h-5 w-5 text-emerald-600" />
              {language === 'ar' ? 'تسجيل دفعة للمورد' : 'Paiement fournisseur'}
            </DialogTitle>
          </DialogHeader>
          {payTargetPurchase && (
            <div className="space-y-4 mt-2">
              <div className="bg-muted/50 rounded-lg p-3 space-y-1 text-sm">
                <div className="flex justify-between">
                  <span className="text-muted-foreground">{language === 'ar' ? 'الفاتورة' : 'Facture'}</span>
                  <span className="font-medium">{payTargetPurchase.invoice_number}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">{language === 'ar' ? 'المورد' : 'Fournisseur'}</span>
                  <span className="font-medium">{payTargetPurchase.supplier_name}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">{language === 'ar' ? 'الإجمالي' : 'Total'}</span>
                  <span>{payTargetPurchase.total.toFixed(2)} {t.currency}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">{language === 'ar' ? 'المدفوع سابقًا' : 'Déjà payé'}</span>
                  <span className="text-emerald-600">{payTargetPurchase.paid_amount.toFixed(2)} {t.currency}</span>
                </div>
                <div className="flex justify-between border-t pt-1 font-semibold">
                  <span>{language === 'ar' ? 'المتبقي' : 'Restant'}</span>
                  <span className="text-red-600">{payTargetPurchase.remaining.toFixed(2)} {t.currency}</span>
                </div>
              </div>
              <div>
                <Label>{language === 'ar' ? 'مبلغ الدفعة (كامل أو جزئي)' : 'Montant (total ou partiel)'}</Label>
                <Input
                  type="number" min="0" step="any" max={payTargetPurchase.remaining}
                  value={payPurchaseAmount}
                  onChange={(e) => setPayPurchaseAmount(e.target.value)}
                  data-testid="pay-purchase-amount"
                  autoFocus
                />
              </div>
              <div>
                <Label className="text-xs">{t.paymentMethod}</Label>
                <div className="grid grid-cols-5 gap-1.5 mt-1" data-testid="pay-purchase-methods">
                  <Button type="button" variant={payPurchaseMethod === 'cash' ? 'default' : 'outline'} size="sm" onClick={() => setPayPurchaseMethod('cash')} className="h-8 text-xs px-1"><Banknote className="h-3.5 w-3.5 me-1" />{t.cash}</Button>
                  <Button type="button" variant={payPurchaseMethod === 'bank' ? 'default' : 'outline'} size="sm" onClick={() => setPayPurchaseMethod('bank')} className="h-8 text-xs px-1"><CreditCard className="h-3.5 w-3.5 me-1" />{t.bank}</Button>
                  <Button type="button" variant={payPurchaseMethod === 'wallet' ? 'default' : 'outline'} size="sm" onClick={() => setPayPurchaseMethod('wallet')} className="h-8 text-xs px-1"><Wallet className="h-3.5 w-3.5 me-1" />{t.wallet}</Button>
                  <Button type="button" variant={payPurchaseMethod === 'safe' ? 'default' : 'outline'} size="sm" onClick={() => setPayPurchaseMethod('safe')} className="h-8 text-xs px-1"><Vault className="h-3.5 w-3.5 me-1" />{t.safe}</Button>
                  <Button type="button" variant={payPurchaseMethod === 'personal' ? 'default' : 'outline'} size="sm" onClick={() => setPayPurchaseMethod('personal')} className="h-8 text-xs px-1"><PiggyBank className="h-3.5 w-3.5 me-1" />{t.personalMoney}</Button>
                </div>
              </div>
              {Array.isArray(payTargetPurchase.payments) && payTargetPurchase.payments.length > 0 && (
                <div className="text-xs space-y-1">
                  <Label className="text-xs">{language === 'ar' ? 'الدفعات السابقة' : 'Paiements précédents'}</Label>
                  {payTargetPurchase.payments.map((pay, idx) => (
                    <div key={pay.id || idx} className="flex justify-between bg-muted/40 rounded px-2 py-1">
                      <span>{formatDate(pay.at)}{pay.by ? ` — ${pay.by}` : ''}</span>
                      <span className="font-medium">{Math.abs(pay.amount).toFixed(2)} {t.currency}</span>
                    </div>
                  ))}
                </div>
              )}
              <Button onClick={handlePayPurchase} disabled={payingPurchase} className="w-full bg-emerald-600 hover:bg-emerald-700"
                data-testid="pay-purchase-submit">
                {payingPurchase
                  ? <RefreshCw className="h-4 w-4 animate-spin me-2" />
                  : <Check className="h-4 w-4 me-2" />}
                {language === 'ar' ? 'تأكيد الدفعة' : 'Confirmer le paiement'}
              </Button>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}
