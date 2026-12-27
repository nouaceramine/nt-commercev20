import { useState } from 'react';
import apiClient from '../../lib/apiClient';
import { errText } from '../../lib/errorText';
import { Card, CardContent, CardHeader, CardTitle } from '../../components/ui/card';
import { Button } from '../../components/ui/button';
import { Input } from '../../components/ui/input';
import {
  Dialog, DialogContent, DialogHeader, DialogTitle,
} from '../../components/ui/dialog';
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '../../components/ui/table';
import { ShoppingBag, Eye, Pencil, Trash2, FileText, Undo2, CheckSquare, Ship, Banknote, MessageSquareWarning, Check, X } from 'lucide-react';
import { Badge } from '../../components/ui/badge';
import { toast } from 'sonner';
import PrintButton from '../../components/print/PrintButton';

export function PurchaseHistoryTab({ purchases, formatDate, getStatusBadge, viewPurchaseDetails, openEditPurchaseDialog, confirmDeletePurchase, confirmStockPurchase, reopenPurchase, openLandedCosts, openPayPurchaseDialog, t, language, isManager = false, refreshPurchases = null }) {
  const isAr = language === 'ar';
  const [reqTarget, setReqTarget] = useState(null);
  const [reqReason, setReqReason] = useState('');
  const [reqBusy, setReqBusy] = useState(false);

  const submitReq = async () => {
    if (!reqTarget) return;
    if (reqReason.trim().length < 2) { toast.error(isAr ? 'اكتب سبب طلب الإلغاء بوضوح' : 'Motif requis'); return; }
    setReqBusy(true);
    try {
      await apiClient.post(`/purchases/${reqTarget.id}/cancel-request`, { reason: reqReason.trim() });
      toast.success(isAr ? 'أُرسل طلب الإلغاء للمدير — لا يُلغى الصنف إلا بموافقة المدير' : 'Demande envoyée au gérant');
      setReqTarget(null); setReqReason('');
      if (refreshPurchases) refreshPurchases();
    } catch (e) { toast.error(errText(e)); }
    finally { setReqBusy(false); }
  };

  const approveReq = async (p) => {
    if (!window.confirm(isAr ? `الموافقة على إلغاء المشتريات ${p.code || p.invoice_number}؟\nستُعكس حركة المخزون ودين المورد والمبلغ المدفوع بالكامل.` : 'Approuver l’annulation ?')) return;
    try {
      await apiClient.post(`/purchases/${p.id}/cancel-request/approve`);
      toast.success(isAr ? 'تمت الموافقة وأُلغيت الفاتورة بعكس كل قيودها' : 'Annulation approuvée');
      if (refreshPurchases) refreshPurchases();
    } catch (e) { toast.error(errText(e)); }
  };

  const rejectReq = async (p) => {
    try {
      await apiClient.post(`/purchases/${p.id}/cancel-request/reject`, { note: '' });
      toast.success(isAr ? 'رُفض طلب الإلغاء وبقيت الفاتورة سارية' : 'Demande refusée');
      if (refreshPurchases) refreshPurchases();
    } catch (e) { toast.error(errText(e)); }
  };

  return (
    <>
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <FileText className="h-5 w-5" />
          {language === 'ar' ? 'سجل المشتريات' : 'Historique des achats'}
        </CardTitle>
      </CardHeader>
      <CardContent>
        {purchases.length === 0 ? (
          <div className="text-center py-12">
            <ShoppingBag className="h-16 w-16 text-muted-foreground mx-auto mb-4" />
            <p className="text-muted-foreground">{language === 'ar' ? 'لا توجد مشتريات' : 'Aucun achat'}</p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{language === 'ar' ? 'رقم الفاتورة' : 'N° Facture'}</TableHead>
                  <TableHead className="w-[100px]">{language === 'ar' ? 'الرمز' : 'Code'}</TableHead>
                  <TableHead>{language === 'ar' ? 'المورد' : 'Fournisseur'}</TableHead>
                  <TableHead>{language === 'ar' ? 'التاريخ' : 'Date'}</TableHead>
                  <TableHead>{language === 'ar' ? 'الإجمالي' : 'Total'}</TableHead>
                  <TableHead>{language === 'ar' ? 'المدفوع' : 'Payé'}</TableHead>
                  <TableHead>{language === 'ar' ? 'المتبقي' : 'Restant'}</TableHead>
                  <TableHead>{language === 'ar' ? 'الحالة' : 'Statut'}</TableHead>
                  <TableHead>{language === 'ar' ? 'المخزون' : 'Stock'}</TableHead>
                  <TableHead className="text-center">{language === 'ar' ? 'الإجراءات' : 'Actions'}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {purchases.map(purchase => (
                  <TableRow key={purchase.id} className="hover:bg-muted/50">
                    <TableCell className="font-medium">{purchase.invoice_number}</TableCell>
                    <TableCell>
                      <span className="font-mono text-xs font-semibold text-primary bg-primary/10 px-2 py-0.5 rounded">
                        {purchase.code || '—'}
                      </span>
                    </TableCell>
                    <TableCell>{purchase.supplier_name}</TableCell>
                    <TableCell>{formatDate(purchase.created_at)}</TableCell>
                    <TableCell className="font-semibold">{purchase.total.toFixed(2)} {t.currency}</TableCell>
                    <TableCell className="text-emerald-600">{purchase.paid_amount.toFixed(2)} {t.currency}</TableCell>
                    <TableCell className={purchase.remaining > 0 ? 'text-red-600 font-semibold' : ''}>
                      {purchase.remaining.toFixed(2)} {t.currency}
                    </TableCell>
                    <TableCell>{getStatusBadge(purchase.status)}</TableCell>
                    <TableCell>
                      {purchase.stock_status === 'draft'
                        ? <Badge variant="outline" className="text-amber-600 border-amber-300">{language === 'ar' ? 'مسودة' : 'Brouillon'}</Badge>
                        : <Badge className="bg-emerald-100 text-emerald-700">{language === 'ar' ? 'مؤكد' : 'Confirmé'}</Badge>}
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-col items-center gap-1">
                        <div className="flex items-center justify-center gap-1">
                          <PrintButton docType="purchase" record={purchase} className="h-8 w-8" />
                          <Button variant="ghost" size="icon" className="h-8 w-8 text-blue-600 hover:bg-blue-50"
                            onClick={() => viewPurchaseDetails(purchase)}
                            title={language === 'ar' ? 'عرض' : 'Voir'}
                            data-testid={`view-purchase-${purchase.id}`}>
                            <Eye className="h-4 w-4" />
                          </Button>
                          <Button variant="ghost" size="icon" className={`h-8 w-8 ${purchase.landed ? 'text-emerald-600 hover:bg-emerald-50' : 'text-cyan-600 hover:bg-cyan-50'}`}
                            onClick={() => openLandedCosts && openLandedCosts(purchase)}
                            title={language === 'ar' ? 'التكاليف الإضافية (شحن/جمركة)' : 'Couts additionnels'}
                            data-testid={`landed-purchase-${purchase.id}`}>
                            <Ship className="h-4 w-4" />
                          </Button>
                          {purchase.remaining > 0 && openPayPurchaseDialog && (
                            <Button variant="ghost" size="icon" className="h-8 w-8 text-emerald-600 hover:bg-emerald-50"
                              onClick={() => openPayPurchaseDialog(purchase)}
                              title={language === 'ar' ? 'تسجيل دفعة' : 'Enregistrer un paiement'}
                              data-testid={`pay-purchase-${purchase.id}`}>
                              <Banknote className="h-4 w-4" />
                            </Button>
                          )}
                          <Button variant="ghost" size="icon" className="h-8 w-8 text-amber-600 hover:bg-amber-50"
                            onClick={() => openEditPurchaseDialog(purchase)}
                            title={language === 'ar' ? 'تعديل كامل (كميات وأسعار وأصناف)' : 'Modifier'}
                            data-testid={`edit-purchase-${purchase.id}`}>
                            <Pencil className="h-4 w-4" />
                          </Button>
                          {purchase.stock_status === 'draft' && (
                            <Button variant="ghost" size="icon" className="h-8 w-8 text-emerald-600 hover:bg-emerald-50"
                              onClick={() => confirmStockPurchase(purchase)}
                              title={language === 'ar' ? 'تأكيد المخزون' : 'Confirmer stock'}
                              data-testid={`confirm-stock-${purchase.id}`}>
                              <CheckSquare className="h-4 w-4" />
                            </Button>
                          )}
                          {/* p672: العامل لا يلغي المشتريات — حذف/إعادة فتح للمدير فقط */}
                          {isManager && purchase.stock_status !== 'draft' && (
                            <Button variant="ghost" size="icon" className="h-8 w-8 text-slate-600 hover:bg-slate-100"
                              onClick={() => reopenPurchase(purchase)}
                              title={language === 'ar' ? 'إعادة فتح' : 'Rouvrir'}
                              data-testid={`reopen-purchase-${purchase.id}`}>
                              <Undo2 className="h-4 w-4" />
                            </Button>
                          )}
                          {isManager && purchase.cancel_request?.status !== 'pending' && (
                            <Button variant="ghost" size="icon" className="h-8 w-8 text-red-600 hover:bg-red-50"
                              onClick={() => confirmDeletePurchase(purchase)}
                              title={language === 'ar' ? 'حذف (مدير فقط)' : 'Supprimer'}
                              data-testid={`delete-purchase-${purchase.id}`}>
                              <Trash2 className="h-4 w-4" />
                            </Button>
                          )}
                        </div>
                        {purchase.cancel_request?.status === 'pending' ? (
                          <div className="flex flex-col items-center gap-1" data-testid={`cancel-request-box-${purchase.id}`}>
                            <Badge variant="outline" className="bg-amber-50 text-amber-800 border-amber-300 text-[10px] whitespace-nowrap"
                              title={`${purchase.cancel_request.reason || ''} — ${purchase.cancel_request.requested_by_name || ''}`}
                              data-testid={`cancel-request-badge-${purchase.id}`}>
                              {isAr ? 'طلب إلغاء بانتظار المدير' : 'Annulation demandée'}
                            </Badge>
                            {isManager && (
                              <div className="flex items-center gap-1">
                                <Button size="sm" variant="outline" className="h-6 px-1.5 text-[10px] bg-emerald-50 text-emerald-700 border-emerald-300" onClick={() => approveReq(purchase)} data-testid={`approve-cancel-${purchase.id}`}>
                                  <Check className="h-3 w-3 ml-0.5" />{isAr ? 'موافقة' : 'Approuver'}
                                </Button>
                                <Button size="sm" variant="outline" className="h-6 px-1.5 text-[10px] bg-red-50 text-red-700 border-red-300" onClick={() => rejectReq(purchase)} data-testid={`reject-cancel-${purchase.id}`}>
                                  <X className="h-3 w-3 ml-0.5" />{isAr ? 'رفض' : 'Refuser'}
                                </Button>
                              </div>
                            )}
                          </div>
                        ) : (
                          !isManager && (
                            <Button size="sm" variant="outline" className="h-7 px-2 text-[11px] text-red-700 border-red-200 hover:bg-red-50" onClick={() => { setReqTarget(purchase); setReqReason(''); }} data-testid={`request-cancel-purchase-${purchase.id}`}>
                              <MessageSquareWarning className="h-3.5 w-3.5 ml-1" />{isAr ? 'طلب إلغاء من المدير' : 'Demander annulation'}
                            </Button>
                          )
                        )}
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </CardContent>
    </Card>
      {/* p672: حوار سبب طلب الإلغاء للعامل */}
      <Dialog open={!!reqTarget} onOpenChange={(o) => { if (!reqBusy && !o) setReqTarget(null); }}>
        <DialogContent dir="rtl" className="max-w-md" data-testid="cancel-request-dialog">
          <DialogHeader>
            <DialogTitle>{isAr ? 'طلب إلغاء فاتورة مشتريات للمدير' : 'Demande d’annulation au gérant'}</DialogTitle>
          </DialogHeader>
          {reqTarget && (
            <div className="space-y-3 text-sm">
              <p className="text-xs text-muted-foreground leading-relaxed bg-amber-50 border border-amber-200 rounded-lg p-2.5">
                {isAr ? `لا يمكنك إلغاء المشتريات بنفسك. سيصل طلبك للمدير مع السبب، وعند موافقته فقط تُلغى فاتورة «${reqTarget.code || reqTarget.invoice_number}» ويُعكس مخزونها ومبلغها.` : ''}
              </p>
              <div>
                <label className="text-xs font-bold">سبب الإلغاء *</label>
                <Input value={reqReason} onChange={e => setReqReason(e.target.value)} placeholder={isAr ? 'مثال: فاتورة مكررة / كمية خاطئة في الإدخال' : 'Motif'} className="mt-1" data-testid="cancel-request-reason" />
              </div>
              <Button onClick={submitReq} disabled={reqBusy} className="w-full" data-testid="cancel-request-submit">
                {reqBusy ? '…' : (isAr ? 'إرسال الطلب للمدير' : 'Envoyer la demande')}
              </Button>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}