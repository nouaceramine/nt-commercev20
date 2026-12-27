import { useState, useEffect, useCallback } from 'react';
import apiClient from '../lib/apiClient';
import { localDateKey } from '../lib/periodRanges';
import { useLanguage } from '../contexts/LanguageContext';
import { useAuth } from '../contexts/AuthContext';
import { useDateFormat } from '../contexts/DateFormatContext';
import { Layout } from '../components/Layout';
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '../components/ui/card';
import { Button } from '../components/ui/button';
import { Badge } from '../components/ui/badge';
import { Input } from '../components/ui/input';
import { Progress as _Progress } from '../components/ui/progress';
import { Tabs as _Tabs, TabsContent as _TabsContent, TabsList as _TabsList, TabsTrigger as _TabsTrigger } from '../components/ui/tabs';
import {
  TrendingUp,
  TrendingDown,
  DollarSign,
  CreditCard as _CreditCard,
  AlertTriangle,
  Clock,
  CheckCircle,
  XCircle,
  ArrowUpRight as _ArrowUpRight,
  ArrowDownRight as _ArrowDownRight,
  Wallet,
  Receipt as _Receipt,
  PieChart as _PieChart,
  BarChart3,
  Brain,
  Sparkles,
  RefreshCw,
  ChevronRight as _ChevronRight
} from 'lucide-react';
import {
  LineChart as _LineChart,
  Line as _Line,
  AreaChart,
  Area,
  BarChart as _BarChart,
  Bar as _Bar,
  PieChart as _RechartsPie,
  Pie as _Pie,
  Cell as _Cell,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend as _Legend,
  ResponsiveContainer
} from 'recharts';

const _COLORS = ['#10b981', '#3b82f6', '#f59e0b', '#ef4444', '#8b5cf6', '#ec4899'];

// p160: content extracted so it can be embedded in the unified DashboardPage (/)
export function SmartDashboardContent() {
  const { t: _t, isRTL, language } = useLanguage();
  const { user: _user, isFeatureEnabled } = useAuth();
  // p543: AI widgets gated on ai_bots — disabled profiles (e.g. restaurant, P542)
  // previously fired four /ai/* calls that 403'd and raised the global
  // "ليس لديك صلاحية للوصول" toast on every dashboard visit.
  const aiEnabled = isFeatureEnabled('ai_bots');
  const { formatCurrency, formatNumber: _formatNumber, formatDate: _formatDate, formatPercent: _formatPercent } = useDateFormat();
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  
  // Dashboard data states
  const [financialHealth, setFinancialHealth] = useState(null);
  const [insights, setInsights] = useState([]);
  const [alerts, setAlerts] = useState([]);
  const [dailySummary, setDailySummary] = useState(null);
  const [summaryMode, setSummaryMode] = useState('today');
  const [summaryDate, setSummaryDate] = useState(() => localDateKey());
  const [customSummaryDate, setCustomSummaryDate] = useState(() => localDateKey());
  const [summaryBusy, setSummaryBusy] = useState(false);
  const [forecast, setForecast] = useState(null);
  const [revenueData, setRevenueData] = useState([]);
  const [_expenseData, _setExpenseData] = useState([]);
  
  const fetchDashboardData = useCallback(async () => {
    // p543: skip AI fetches entirely when the feature is off — render empty state
    if (!aiEnabled) {
      setFinancialHealth(null);
      setInsights([]);
      setAlerts([]);
      setForecast(null);
      setRevenueData([]);
      setLoading(false);
      setRefreshing(false);
      return;
    }
    try {
      const [healthRes, insightsRes, forecastRes] = await Promise.all([
        apiClient.get(`/ai/financial-health`).catch(() => ({ data: null })),
        apiClient.get(`/ai/insights`).catch(() => ({ data: { insights: [], alerts: [] } })),
        apiClient.get(`/ai/forecast/revenue?periods=6`).catch(() => ({ data: null }))
      ]);
      
      setFinancialHealth(healthRes.data);
      setInsights(insightsRes.data?.insights || []);
      setAlerts(insightsRes.data?.alerts || []);
      setForecast(forecastRes.data);
      
      // Process revenue data for chart
      if (forecastRes.data?.historical_data) {
        setRevenueData(forecastRes.data.historical_data.map(d => ({
          name: d.period,
          revenue: d.revenue || d.value || 0
        })));
      }
      
    } catch (error) {
      console.error('Error fetching dashboard data:', error);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  
  useEffect(() => {
    fetchDashboardData();
  }, [fetchDashboardData]);
  
  const fetchExactDaySummary = useCallback(async () => {
    setSummaryBusy(true);
    try {
      const r = await apiClient.get(`/reports/day-summary?date=${summaryDate}`);
      setDailySummary(r.data || null);
    } catch (_e) {
      setDailySummary({ date: summaryDate, revenue: 0, expenses: 0, net_income: 0, transactions_count: 0, highlights: [] });
    } finally {
      setSummaryBusy(false);
    }
  }, [summaryDate]);

  useEffect(() => { fetchExactDaySummary(); }, [fetchExactDaySummary]);

  const handleRefresh = () => {
    setRefreshing(true);
    fetchDashboardData();
  };
  
  const _getScoreColor = (score) => {
    if (score >= 80) return 'text-emerald-500';
    if (score >= 60) return 'text-yellow-500';
    if (score >= 40) return 'text-orange-500';
    return 'text-red-500';
  };
  
  const getScoreBgColor = (score) => {
    if (score >= 80) return 'bg-emerald-500';
    if (score >= 60) return 'bg-yellow-500';
    if (score >= 40) return 'bg-orange-500';
    return 'bg-red-500';
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center min-h-[40vh]">
        <div className="text-center">
          <div className="spinner mx-auto mb-4" />
          <p className="text-muted-foreground">{language === 'ar' ? 'جاري تحميل لوحة التحكم الذكية...' : 'Chargement du tableau de bord intelligent...'}</p>
        </div>
      </div>
    );
  }

  return (
      <div className="space-y-6 animate-fade-in" data-testid="smart-dashboard">
        {/* Header */}
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h1 className="text-3xl font-bold tracking-tight flex items-center gap-2">
              <Brain className="h-8 w-8 text-primary" />
              {language === 'ar' ? 'لوحة التحكم الذكية' : 'Tableau de Bord Intelligent'}
            </h1>
            <p className="text-muted-foreground mt-1">
              {language === 'ar' ? 'تحليلات مالية متقدمة مدعومة بالذكاء الاصطناعي' : 'Analyses financières avancées alimentées par l\'IA'}
            </p>
          </div>
          <Button 
            onClick={handleRefresh} 
            variant="outline" 
            className="gap-2"
            disabled={refreshing}
            data-testid="refresh-dashboard-btn"
          >
            <RefreshCw className={`h-4 w-4 ${refreshing ? 'animate-spin' : ''}`} />
            {language === 'ar' ? 'تحديث' : 'Actualiser'}
          </Button>
        </div>

        {/* Financial Health Score */}
        {financialHealth && (
          <Card className="bg-gradient-to-br from-primary/5 to-primary/10 border-primary/20" data-testid="financial-health-card">
            <CardContent className="p-6">
              <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-6">
                <div className="flex items-center gap-6">
                  <div className="relative">
                    <div className={`w-24 h-24 rounded-full ${getScoreBgColor(financialHealth.overall_score)} flex items-center justify-center`}>
                      <span className="text-3xl font-bold text-foreground">{Math.round(financialHealth.overall_score)}</span>
                    </div>
                    <Sparkles className="absolute -top-1 -right-1 h-6 w-6 text-yellow-400" />
                  </div>
                  <div>
                    <h3 className="text-xl font-semibold">{language === 'ar' ? 'مؤشر الصحة المالية' : 'Indice de Santé Financière'}</h3>
                    <p className="text-muted-foreground">
                      {financialHealth.overall_score >= 80 
                        ? (language === 'ar' ? 'ممتاز - وضعك المالي قوي' : 'Excellent - Votre situation financière est solide')
                        : financialHealth.overall_score >= 60
                        ? (language === 'ar' ? 'جيد - مع بعض نقاط التحسين' : 'Bon - Avec quelques points à améliorer')
                        : (language === 'ar' ? 'يحتاج انتباه - راجع التوصيات' : 'Attention requise - Consultez les recommandations')
                      }
                    </p>
                  </div>
                </div>
                
                <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
                  {financialHealth.health_indicators?.map((indicator, index) => (
                    <div key={`stat-${indicator.name || index}`} className="text-center">
                      <div className={`text-2xl font-bold ${
                        indicator.status === 'good' ? 'text-emerald-500' : 
                        indicator.status === 'warning' ? 'text-yellow-500' : 'text-red-500'
                      }`}>
                        {typeof indicator.value === 'number' ? indicator.value.toFixed(1) : indicator.value}
                      </div>
                      <div className="text-sm text-muted-foreground">{indicator.name}</div>
                    </div>
                  ))}
                </div>
              </div>
            </CardContent>
          </Card>
        )}

        {/* Quick Stats */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          <Card data-testid="stat-revenue">
            <CardContent className="p-6">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-sm text-muted-foreground">{language === 'ar' ? 'إيرادات الشهر' : 'Revenus du mois'}</p>
                  <p className="text-2xl font-bold">{formatCurrency(financialHealth?.monthly_revenue)}</p>
                </div>
                <div className="p-3 bg-emerald-100 dark:bg-emerald-900/30 rounded-full">
                  <TrendingUp className="h-6 w-6 text-emerald-600" />
                </div>
              </div>
            </CardContent>
          </Card>
          
          <Card data-testid="stat-expenses">
            <CardContent className="p-6">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-sm text-muted-foreground">{language === 'ar' ? 'مصروفات الشهر' : 'Dépenses du mois'}</p>
                  <p className="text-2xl font-bold">{formatCurrency(financialHealth?.monthly_expenses)}</p>
                </div>
                <div className="p-3 bg-red-100 dark:bg-red-900/30 rounded-full">
                  <TrendingDown className="h-6 w-6 text-red-600" />
                </div>
              </div>
            </CardContent>
          </Card>
          
          <Card data-testid="stat-profit">
            <CardContent className="p-6">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-sm text-muted-foreground">{language === 'ar' ? 'صافي الربح' : 'Bénéfice net'}</p>
                  <p className={`text-2xl font-bold ${(financialHealth?.net_income || 0) >= 0 ? 'text-emerald-600' : 'text-red-600'}`}>
                    {formatCurrency(financialHealth?.net_income)}
                  </p>
                </div>
                <div className={`p-3 rounded-full ${(financialHealth?.net_income || 0) >= 0 ? 'bg-emerald-100 dark:bg-emerald-900/30' : 'bg-red-100 dark:bg-red-900/30'}`}>
                  <DollarSign className={`h-6 w-6 ${(financialHealth?.net_income || 0) >= 0 ? 'text-emerald-600' : 'text-red-600'}`} />
                </div>
              </div>
            </CardContent>
          </Card>
          
          <Card data-testid="stat-cash">
            <CardContent className="p-6">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-sm text-muted-foreground">{language === 'ar' ? 'الرصيد النقدي' : 'Solde de caisse'}</p>
                  <p className="text-2xl font-bold">{formatCurrency(financialHealth?.cash_balance)}</p>
                </div>
                <div className="p-3 bg-blue-100 dark:bg-blue-900/30 rounded-full">
                  <Wallet className="h-6 w-6 text-blue-600" />
                </div>
              </div>
              {financialHealth?.cash_runway_days && (
                <p className="text-xs text-muted-foreground mt-2">
                  {language === 'ar' ? `يكفي لـ ${financialHealth.cash_runway_days} يوم` : `Suffisant pour ${financialHealth.cash_runway_days} jours`}
                </p>
              )}
            </CardContent>
          </Card>
        </div>

        {/* Charts Row */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          {/* Revenue Chart */}
          <Card data-testid="revenue-chart">
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <BarChart3 className="h-5 w-5" />
                {language === 'ar' ? 'تطور الإيرادات' : 'Évolution des Revenus'}
              </CardTitle>
            </CardHeader>
            <CardContent>
              {revenueData.length > 0 ? (
                <ResponsiveContainer width="100%" height={300}>
                  <AreaChart data={revenueData}>
                    <defs>
                      <linearGradient id="colorRevenue" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="5%" stopColor="#10b981" stopOpacity={0.3}/>
                        <stop offset="95%" stopColor="#10b981" stopOpacity={0}/>
                      </linearGradient>
                    </defs>
                    <CartesianGrid strokeDasharray="3 3" className="stroke-muted" />
                    <XAxis dataKey="name" className="text-xs" />
                    <YAxis className="text-xs" />
                    <Tooltip 
                      formatter={(value) => [formatCurrency(value), language === 'ar' ? 'الإيرادات' : 'Revenus']}
                      contentStyle={{ direction: isRTL ? 'rtl' : 'ltr' }}
                    />
                    <Area 
                      type="monotone" 
                      dataKey="revenue" 
                      stroke="#10b981" 
                      strokeWidth={2}
                      fillOpacity={1} 
                      fill="url(#colorRevenue)" 
                    />
                  </AreaChart>
                </ResponsiveContainer>
              ) : (
                <div className="h-[300px] flex items-center justify-center text-muted-foreground">
                  {language === 'ar' ? 'لا توجد بيانات كافية' : 'Données insuffisantes'}
                </div>
              )}
            </CardContent>
          </Card>

          {/* AI Insights */}
          <Card data-testid="ai-insights">
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <Sparkles className="h-5 w-5 text-yellow-500" />
                {language === 'ar' ? 'رؤى الذكاء الاصطناعي' : 'Insights IA'}
              </CardTitle>
              <CardDescription>
                {language === 'ar' ? 'تحليلات وتوصيات ذكية' : 'Analyses et recommandations intelligentes'}
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              {insights.length > 0 ? (
                insights.slice(0, 5).map((insight, index) => (
                  <div 
                    key={`insight-${insight.id || index}`} 
                    className="flex items-start gap-3 p-3 rounded-lg bg-muted/50 hover:bg-muted transition-colors"
                  >
                    <div className={`p-2 rounded-full ${
                      insight.priority === 'high' || insight.priority === 'critical' 
                        ? 'bg-red-100 dark:bg-red-900/30' 
                        : insight.priority === 'medium'
                        ? 'bg-yellow-100 dark:bg-yellow-900/30'
                        : 'bg-blue-100 dark:bg-blue-900/30'
                    }`}>
                      {insight.insight_type === 'revenue_trend' ? <TrendingUp className="h-4 w-4" /> :
                       insight.insight_type === 'expense_alert' ? <AlertTriangle className="h-4 w-4" /> :
                       insight.insight_type === 'cash_flow_risk' ? <Wallet className="h-4 w-4" /> :
                       <Sparkles className="h-4 w-4" />}
                    </div>
                    <div className="flex-1">
                      <p className="font-medium text-sm">{language === 'ar' ? insight.title_ar : insight.title}</p>
                      <p className="text-xs text-muted-foreground">{language === 'ar' ? insight.description_ar : insight.description}</p>
                    </div>
                    <Badge variant={
                      insight.priority === 'high' || insight.priority === 'critical' ? 'destructive' :
                      insight.priority === 'medium' ? 'warning' : 'secondary'
                    }>
                      {insight.priority}
                    </Badge>
                  </div>
                ))
              ) : (
                <div className="text-center py-8 text-muted-foreground">
                  <Brain className="h-12 w-12 mx-auto mb-2 opacity-50" />
                  <p>{language === 'ar' ? 'سيتم إنشاء الرؤى قريباً' : 'Les insights seront générés bientôt'}</p>
                </div>
              )}
            </CardContent>
          </Card>
        </div>

        {/* Alerts Section */}
        {alerts.length > 0 && (
          <Card className="border-red-200 dark:border-red-800" data-testid="alerts-section">
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-red-600">
                <AlertTriangle className="h-5 w-5" />
                {language === 'ar' ? 'تنبيهات تحتاج انتباهك' : 'Alertes nécessitant votre attention'}
              </CardTitle>
            </CardHeader>
            <CardContent>
              <div className="space-y-3">
                {alerts.slice(0, 5).map((alert, index) => (
                  <div 
                    key={`alert-${alert.id || index}`}
                    className="flex items-center justify-between p-3 rounded-lg bg-red-50 dark:bg-red-900/20"
                  >
                    <div className="flex items-center gap-3">
                      <XCircle className="h-5 w-5 text-red-500" />
                      <div>
                        <p className="font-medium">{alert.title}</p>
                        <p className="text-sm text-muted-foreground">{alert.description}</p>
                      </div>
                    </div>
                    <Badge variant="destructive">{alert.severity}</Badge>
                  </div>
                ))}
              </div>
            </CardContent>
          </Card>
        )}

        {/* Daily Summary — exact local date, independent from AI */}
        <Card data-testid="daily-summary">
          <CardHeader className="pb-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <CardTitle className="flex items-center gap-2">
                <Clock className="h-5 w-5" />
                {language === 'ar' ? 'ملخص اليوم' : 'Résumé du Jour'}
                {dailySummary?.date && <span className="text-xs font-normal text-muted-foreground" dir="ltr">{dailySummary.date}</span>}
                {summaryBusy && <RefreshCw className="h-4 w-4 animate-spin text-muted-foreground" />}
              </CardTitle>
              <div className="flex flex-wrap items-center gap-1.5" data-testid="summary-date-controls">
                {[
                  ['today', language === 'ar' ? 'اليوم' : 'Aujourd’hui'],
                  ['yesterday', language === 'ar' ? 'الأمس' : 'Hier'],
                  ['custom', language === 'ar' ? 'تخصيص اليوم' : 'Date'],
                ].map(([key, label]) => (
                  <Button key={key} size="sm" className="h-8 text-xs font-bold" variant={summaryMode === key ? 'default' : 'outline'}
                    data-testid={`summary-mode-${key}`}
                    onClick={() => {
                      setSummaryMode(key);
                      if (key === 'today') setSummaryDate(localDateKey());
                      else if (key === 'yesterday') { const d = new Date(); d.setDate(d.getDate() - 1); setSummaryDate(localDateKey(d)); }
                    }}>{label}</Button>
                ))}
              </div>
            </div>
          </CardHeader>
          <CardContent>
            {summaryMode === 'custom' && (
              <div className="flex flex-wrap items-center gap-2 mb-4 rounded-lg border p-2 bg-muted/20" data-testid="summary-custom-row">
                <Input type="date" value={customSummaryDate} onChange={e => setCustomSummaryDate(e.target.value)} className="w-40" dir="ltr" data-testid="summary-custom-date" />
                <Button size="sm" className="h-9 font-bold" disabled={!customSummaryDate || summaryBusy}
                  onClick={() => setSummaryDate(customSummaryDate)} data-testid="summary-custom-apply">
                  {language === 'ar' ? 'عرض اليوم' : 'Afficher'}
                </Button>
              </div>
            )}
            {dailySummary ? (
              <>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
                  <div className="text-center p-3 rounded-lg bg-emerald-50 dark:bg-emerald-900/20">
                    <p className="text-xl font-bold text-emerald-600" data-testid="summary-revenue">{formatCurrency(dailySummary.revenue)}</p>
                    <p className="text-xs text-muted-foreground">{language === 'ar' ? 'الإيرادات' : 'Revenus'}</p>
                  </div>
                  <div className="text-center p-3 rounded-lg bg-red-50 dark:bg-red-900/20">
                    <p className="text-xl font-bold text-red-600" data-testid="summary-expenses">{formatCurrency(dailySummary.expenses)}</p>
                    <p className="text-xs text-muted-foreground">{language === 'ar' ? 'المصروفات' : 'Dépenses'}</p>
                  </div>
                  <div className="text-center p-3 rounded-lg bg-blue-50 dark:bg-blue-900/20">
                    <p className="text-xl font-bold text-blue-600" data-testid="summary-net">{formatCurrency(dailySummary.net_income)}</p>
                    <p className="text-xs text-muted-foreground">{language === 'ar' ? 'صافي الدخل' : 'Revenu Net'}</p>
                  </div>
                  <div className="text-center p-3 rounded-lg bg-purple-50 dark:bg-purple-900/20">
                    <p className="text-xl font-bold text-purple-600" data-testid="summary-transactions">{dailySummary.transactions_count || 0}</p>
                    <p className="text-xs text-muted-foreground">{language === 'ar' ? 'المعاملات' : 'Transactions'}</p>
                  </div>
                </div>
                {dailySummary.highlights?.length > 0 && (
                  <ul className="space-y-1.5">
                    {dailySummary.highlights.map((highlight, index) => (
                      <li key={`hl-${index}`} className="flex items-center gap-2 text-xs text-muted-foreground">
                        <CheckCircle className="h-3.5 w-3.5 text-emerald-500" />{highlight}
                      </li>
                    ))}
                  </ul>
                )}
              </>
            ) : <p className="text-center text-sm text-muted-foreground py-4">…</p>}
          </CardContent>
        </Card>

        {/* Forecast Section */}
        {forecast && (
          <Card data-testid="forecast-section">
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <TrendingUp className="h-5 w-5" />
                {language === 'ar' ? 'التنبؤات المالية' : 'Prévisions Financières'}
                <Badge variant={forecast.trend === 'up' ? 'default' : forecast.trend === 'down' ? 'destructive' : 'secondary'}>
                  {forecast.trend === 'up' ? (language === 'ar' ? 'صاعد' : 'Hausse') :
                   forecast.trend === 'down' ? (language === 'ar' ? 'هابط' : 'Baisse') :
                   (language === 'ar' ? 'مستقر' : 'Stable')}
                </Badge>
              </CardTitle>
              <CardDescription>
                {language === 'ar' ? `مستوى الثقة: ${(forecast.confidence * 100).toFixed(0)}%` : `Niveau de confiance: ${(forecast.confidence * 100).toFixed(0)}%`}
              </CardDescription>
            </CardHeader>
            <CardContent>
              {forecast.insights?.length > 0 && (
                <div className="space-y-2">
                  {forecast.insights.map((insight, index) => (
                    <div key={`action-${index}`} className="flex items-start gap-2 text-sm">
                      <Sparkles className="h-4 w-4 text-yellow-500 mt-0.5" />
                      <span>{insight}</span>
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>
        )}
      </div>
  );
}

// p160: standalone route kept as a thin wrapper (backward compatibility)
export default function SmartDashboardPage() {
  return (
    <Layout>
      <SmartDashboardContent />
    </Layout>
  );
}
