from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import List, Optional
# ============ PRODUCT MODELS ============

class ProductLotCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    lot_number: Optional[str] = ""
    expiry_date: str
    quantity: float = Field(ge=0, le=1e12, allow_inf_nan=False)
    alert_days: int = Field(default=30, ge=0, le=3650)

    @field_validator("expiry_date")
    @classmethod
    def validate_expiry_date(cls, value):
        from datetime import date
        try:
            parsed = date.fromisoformat(value)
        except (TypeError, ValueError):
            raise ValueError("تاريخ انتهاء الصلاحية يجب أن يكون بصيغة YYYY-MM-DD")
        if parsed.isoformat() != value:
            raise ValueError("تاريخ انتهاء الصلاحية يجب أن يكون بصيغة YYYY-MM-DD")
        return value


class ProductSupplierLinkCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    supplier_id: str = Field(min_length=1)
    purchase_price: float = Field(default=0, ge=0, le=1e12,
                                  allow_inf_nan=False)
    is_default: bool = False

    @field_validator("supplier_id")
    @classmethod
    def validate_supplier_id(cls, value):
        value = (value or "").strip()
        if not value:
            raise ValueError("المورد مطلوب")
        return value


class ProductSupplierLinkUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    supplier_id: Optional[str] = None
    purchase_price: Optional[float] = Field(default=None, ge=0, le=1e12,
                                            allow_inf_nan=False)
    is_default: Optional[bool] = None

    @field_validator("supplier_id")
    @classmethod
    def validate_supplier_id(cls, value):
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("المورد مطلوب")
        return value


class ProductCreate(BaseModel):
    name_en: str  # اسم المنتج (إلزامي)
    name_ar: Optional[str] = ""  # اسم عربي (اختياري)
    description_en: Optional[str] = ""
    description_ar: Optional[str] = ""
    purchase_price: Optional[float] = 0
    wholesale_price: Optional[float] = 0
    retail_price: Optional[float] = 0
    super_wholesale_price: Optional[float] = 0
    tariff_a: Optional[float] = 0
    tariff_b: Optional[float] = 0
    tariff_c: Optional[float] = 0
    tariff_d: Optional[float] = 0
    quantity: float = 0
    image_url: Optional[str] = ""
    images: Optional[List[str]] = []  # معرض الصور: حتى 5 صور (الأولى = الغلاف)
    compatible_models: List[str] = []
    low_stock_threshold: int = 10
    barcode: Optional[str] = ""
    article_code: Optional[str] = ""
    family_id: Optional[str] = None
    brand_id: Optional[str] = None  # p217: ماركة/علامة تجارية
    use_average_price: Optional[bool] = True  # p650/F3: افتراضياً متوسط مرجح للمنتجات الجديدة
    # p661/F11: وحدات الشراء والتحويل — غياب المعامل = سلوك قديم حرفيًا
    purchase_unit: Optional[str] = None       # وحدة الشراء (كرتون/صندوق)
    base_unit: Optional[str] = None           # الوحدة الأساسية للمخزون والبيع
    conversion_factor: Optional[float] = None  # كم وحدة أساسية في وحدة شراء
    # Stock
    unit_of_measure: Optional[str] = "U"
    storage_location: Optional[str] = ""
    qty_per_package: Optional[float] = 1
    is_non_stockable: Optional[bool] = False
    # Sales flags
    is_blocked: Optional[bool] = False
    allow_online_payment: Optional[bool] = True  # p149: السماح بالدفع الإلكتروني لهذا المنتج في المتجر
    shipping_provider: Optional[str] = ""  # p150: فرض شركة شحن معينة للمنتج (فارغ = اختيار الزبون)
    fixed_price: Optional[bool] = False
    force_qty_entry: Optional[bool] = False
    force_price_entry: Optional[bool] = False
    serial_number_tracking: Optional[bool] = False
    # p165: weight-scale products (ميزان)
    sold_by_weight: Optional[bool] = False  # يُباع بالوزن — نقطة البيع تطلب الوزن
    scale_plu: Optional[str] = ""  # كود المنتج (PLU) في باركود الميزان
    # Extra
    tax_rate: Optional[float] = 0
    internal_notes: Optional[str] = ""
    additional_barcodes: Optional[List[str]] = []
    color: Optional[str] = ""
    sizes: Optional[List[str]] = []
    has_variants: Optional[bool] = False
    variants: Optional[List[dict]] = []
    
    @field_validator('name_en')
    @classmethod
    def validate_name_en(cls, v) -> bool:
        if not v or not v.strip():
            raise ValueError('اسم المنتج مطلوب')
        # Remove HTML tags
        import re
        v = re.sub(r'<[^>]+>', '', v)
        v = v.strip()
        if len(v) > 255:
            raise ValueError('اسم المنتج يجب ألا يتجاوز 255 حرف')
        if len(v) < 2:
            raise ValueError('اسم المنتج يجب أن يكون حرفين على الأقل')
        return v
    
    @field_validator('name_ar')
    @classmethod
    def validate_name_ar(cls, v) -> bool:
        if v:
            import re
            v = re.sub(r'<[^>]+>', '', v)
            v = v.strip()
            if len(v) > 255:
                raise ValueError('الاسم العربي يجب ألا يتجاوز 255 حرف')
        return v or ""
    
    @field_validator('purchase_price', 'wholesale_price', 'retail_price', 'super_wholesale_price')
    @classmethod
    def validate_prices(cls, v) -> bool:
        import math
        if v is not None and (not math.isfinite(v) or v < 0):
            raise ValueError('السعر يجب أن يكون رقمًا منتهيًا يساوي صفر أو أكثر')
        # P604: money ceiling (P603-005 doctrine) — 1e308 passes
        # finite+ge0 and was stored verbatim, seeding saturation.
        if v is not None and v > 1e12:
            raise ValueError('السعر يتجاوز السقف المسموح')
        return v or 0
    
    @field_validator('images')
    @classmethod
    def validate_images(cls, v):
        if v and len(v) > 5:
            raise ValueError('الحد الأقصى 5 صور للمنتج')
        return v or []

    @field_validator('quantity', 'low_stock_threshold')
    @classmethod
    def validate_quantity(cls, v) -> bool:
        import math
        if v is not None and (not math.isfinite(v) or v < 0):
            raise ValueError('الكمية يجب أن تكون رقمًا منتهيًا يساوي صفر أو أكثر')
        # P604: quantity ceiling — 1e308 passed finite+ge0 and was
        # committed into products.quantity / warehouse rows.
        if v is not None and v > 1e12:
            raise ValueError('الكمية تتجاوز السقف المسموح')
        return v or 0

    # p501: the remaining numeric fields accepted NaN/Inf (stored poison, then
    # response serialization 500). Same finite+non-negative contract as prices.
    @field_validator('tariff_a', 'tariff_b', 'tariff_c', 'tariff_d', 'tax_rate', 'qty_per_package')
    @classmethod
    def validate_extra_numbers(cls, v):
        import math
        if v is not None and not math.isfinite(v):
            raise ValueError('القيمة الرقمية يجب أن تكون منتهية')
        if v is not None and v < 0:
            raise ValueError('القيمة الرقمية يجب أن تساوي صفر أو أكثر')
        # P604: ceiling on the remaining numeric money fields.
        if v is not None and v > 1e12:
            raise ValueError('القيمة الرقمية تتجاوز السقف المسموح')
        return v

    @field_validator('conversion_factor')
    @classmethod
    def validate_conversion_factor(cls, v):
        import math
        # p661/F11: معامل موجب منتهٍ بسقف معقول — صفر/سالب يقلب التكلفة
        if v is not None and (not math.isfinite(v) or v <= 0 or v > 1e6):
            raise ValueError('معامل التحويل يجب أن يكون موجبًا وحتى 1,000,000')
        return v

class ProductUpdate(BaseModel):
    name_en: Optional[str] = None
    name_ar: Optional[str] = None
    description_en: Optional[str] = None
    description_ar: Optional[str] = None
    purchase_price: Optional[float] = None
    wholesale_price: Optional[float] = None
    retail_price: Optional[float] = None
    super_wholesale_price: Optional[float] = None
    quantity: Optional[float] = None
    image_url: Optional[str] = None
    compatible_models: Optional[List[str]] = None
    low_stock_threshold: Optional[int] = None
    barcode: Optional[str] = None
    article_code: Optional[str] = None  # كود المنتج
    family_id: Optional[str] = None
    brand_id: Optional[str] = None  # p217: ماركة/علامة تجارية
    use_average_price: Optional[bool] = None
    purchase_unit: Optional[str] = None       # p661/F11
    base_unit: Optional[str] = None           # p661/F11
    conversion_factor: Optional[float] = None  # p661/F11
    allow_online_payment: Optional[bool] = None  # p149
    shipping_provider: Optional[str] = None  # p150
    color: Optional[str] = None
    sizes: Optional[List[str]] = None
    has_variants: Optional[bool] = None
    variants: Optional[List[dict]] = None
    sold_by_weight: Optional[bool] = None  # p165
    scale_plu: Optional[str] = None  # p165
    # p501: complete the editable surface — these fields used to bypass
    # validation through the raw update dict (NaN poisoning / type confusion).
    tariff_a: Optional[float] = None
    tariff_b: Optional[float] = None
    tariff_c: Optional[float] = None
    tariff_d: Optional[float] = None
    tax_rate: Optional[float] = None
    qty_per_package: Optional[float] = None
    min_quantity: Optional[float] = None
    images: Optional[List[str]] = None
    additional_barcodes: Optional[List[str]] = None
    unit_of_measure: Optional[str] = None
    storage_location: Optional[str] = None
    is_non_stockable: Optional[bool] = None
    internal_notes: Optional[str] = None
    is_blocked: Optional[bool] = None
    fixed_price: Optional[bool] = None
    force_qty_entry: Optional[bool] = None
    force_price_entry: Optional[bool] = None
    serial_number_tracking: Optional[bool] = None
    # p642: نسبة الربح التقديرية % — تُستخدم لتقدير التكلفة عند غياب سعر الشراء
    # (وصفة ناقصة/لا بيانات). الافتراضي 25% يطبَّق عند غياب الحقل.
    estimated_margin_pct: Optional[float] = Field(default=None, ge=0, le=95,
                                                  allow_inf_nan=False)

    @field_validator('name_en')
    @classmethod
    def validate_update_name_en(cls, v):
        if v is None:
            return v
        import re
        v = re.sub(r'<[^>]+>', '', v).strip()
        if not v:
            raise ValueError('اسم المنتج مطلوب')
        if len(v) > 255:
            raise ValueError('اسم المنتج يجب ألا يتجاوز 255 حرف')
        if len(v) < 2:
            raise ValueError('اسم المنتج يجب أن يكون حرفين على الأقل')
        return v

    @field_validator('name_ar')
    @classmethod
    def validate_update_name_ar(cls, v):
        if v:
            import re
            v = re.sub(r'<[^>]+>', '', v).strip()
            if len(v) > 255:
                raise ValueError('الاسم العربي يجب ألا يتجاوز 255 حرف')
        return v

    @field_validator('purchase_price', 'wholesale_price', 'retail_price', 'super_wholesale_price')
    @classmethod
    def validate_update_prices(cls, v):
        import math
        if v is not None and (not math.isfinite(v) or v < 0):
            raise ValueError('السعر يجب أن يكون رقمًا منتهيًا يساوي صفر أو أكثر')
        # P604: money ceiling (P603-005 doctrine) — 1e308 passes
        # finite+ge0 and was stored verbatim, seeding saturation.
        if v is not None and v > 1e12:
            raise ValueError('السعر يتجاوز السقف المسموح')
        return v

    @field_validator('quantity', 'low_stock_threshold')
    @classmethod
    def validate_update_quantity(cls, v):
        import math
        if v is not None and (not math.isfinite(v) or v < 0):
            raise ValueError('الكمية يجب أن تكون رقمًا منتهيًا يساوي صفر أو أكثر')
        # P604: quantity ceiling — 1e308 passed finite+ge0 and was
        # committed into products.quantity / warehouse rows.
        if v is not None and v > 1e12:
            raise ValueError('الكمية تتجاوز السقف المسموح')
        return v

    @field_validator('tariff_a', 'tariff_b', 'tariff_c', 'tariff_d', 'tax_rate',
                     'qty_per_package', 'min_quantity')
    @classmethod
    def validate_update_extra_numbers(cls, v):
        import math
        if v is not None and not math.isfinite(v):
            raise ValueError('القيمة الرقمية يجب أن تكون منتهية')
        if v is not None and v < 0:
            raise ValueError('القيمة الرقمية يجب أن تساوي صفر أو أكثر')
        # P604: ceiling on the remaining numeric money fields.
        if v is not None and v > 1e12:
            raise ValueError('القيمة الرقمية تتجاوز السقف المسموح')
        return v

    @field_validator('conversion_factor')
    @classmethod
    def validate_update_conversion_factor(cls, v):
        import math
        # p661/F11
        if v is not None and (not math.isfinite(v) or v <= 0 or v > 1e6):
            raise ValueError('معامل التحويل يجب أن يكون موجبًا وحتى 1,000,000')
        return v

    @field_validator('images')
    @classmethod
    def validate_update_images(cls, v):
        if v and len(v) > 5:
            raise ValueError('الحد الأقصى 5 صور للمنتج')
        return v

class ProductResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    # p646-009: optional-with-default — legacy docs may predate the required
    # name_en; must not blind the whole family-products list.
    name_en: str = ""
    name_ar: str = ""
    description_en: str = ""
    description_ar: str = ""
    purchase_price: float = 0
    wholesale_price: float = 0
    retail_price: float = 0
    super_wholesale_price: float = 0
    quantity: float = 0  # p646-009: officially fractional (weighted stock)
    image_url: str = ""
    compatible_models: List[str] = []
    low_stock_threshold: int = 10
    barcode: str = ""
    article_code: str = ""  # كود المنتج
    family_id: str = ""
    family_name: str = ""
    use_average_price: bool = False
    last_purchase_date: Optional[str] = None  # تاريخ آخر شراء
    created_at: str = ""
    updated_at: str = ""
# ============ PRODUCT FAMILY MODELS ============

class ProductFamilyCreate(BaseModel):
    name_en: str = Field(..., min_length=1, max_length=200)
    name_ar: str = Field(..., min_length=1, max_length=200)
    description_en: Optional[str] = ""
    description_ar: Optional[str] = ""
    parent_id: Optional[str] = None  # للعائلات الفرعية
    is_spare_parts: bool = False  # p286: عائلة قطع غيار صيانة — تظهر منتجاتها في مخزون الصيانة

    @field_validator("name_en", "name_ar")
    @classmethod
    def validate_family_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("اسم العائلة مطلوب")
        return value

class ProductFamilyUpdate(BaseModel):
    name_en: Optional[str] = Field(default=None, min_length=1, max_length=200)
    name_ar: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description_en: Optional[str] = None
    description_ar: Optional[str] = None
    parent_id: Optional[str] = None
    is_spare_parts: Optional[bool] = None  # p286

    @field_validator("name_en", "name_ar")
    @classmethod
    def validate_family_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("اسم العائلة مطلوب")
        return value

class ProductFamilyResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    code: str = ""
    name_en: str = ""
    name_ar: str = ""
    description_en: str = ""
    description_ar: str = ""
    parent_id: str = ""
    parent_name: str = ""
    product_count: int = 0
    is_spare_parts: bool = False  # p286
    created_at: str = ""

# ============ OCR & OTHER MODELS ============

class OCRRequest(BaseModel):
    image_base64: str

class OCRResponse(BaseModel):
    extracted_models: List[str]
    raw_text: str
