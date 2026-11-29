from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import Optional
# ============ CUSTOMER MODELS ============

class CustomerCreate(BaseModel):
    name: str
    phone: Optional[str] = ""
    email: Optional[str] = ""
    address: Optional[str] = ""
    notes: Optional[str] = ""
    family_id: Optional[str] = None
    code: Optional[str] = ""  # كود الزبون CL00001
    price_tier: Optional[str] = "retail"  # فئة السعر الافتراضية للزبون
    # الحقول التالية كانت تُرسل من النموذج وتُسقط صامتة — أُضيفت لتُحفظ فعلياً
    national_id: Optional[str] = ""
    commercial_register: Optional[str] = ""
    birthdate: Optional[str] = ""
    customer_type: Optional[str] = "regular"
    # P569-006: bare floats stored NaN/Inf verbatim — one poisoned record
    # 500'd the whole GET /api/customers list (strict JSON).
    max_debt_limit: Optional[float] = Field(0, ge=0, allow_inf_nan=False)
    special_discount: Optional[float] = Field(0, ge=0, allow_inf_nan=False)
    
    @field_validator('name')
    @classmethod
    def validate_name(cls, v) -> bool:
        if not v or not v.strip():
            raise ValueError('اسم الزبون مطلوب')
        import re
        v = re.sub(r'<[^>]+>', '', v)
        v = v.strip()
        if len(v) > 255:
            raise ValueError('الاسم يجب ألا يتجاوز 255 حرف')
        if len(v) < 2:
            raise ValueError('الاسم يجب أن يكون حرفين على الأقل')
        return v
    
    @field_validator('email')
    @classmethod
    def validate_email(cls, v) -> bool:
        if v and v.strip():
            import re
            v = v.strip()
            if not re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', v):
                raise ValueError('البريد الإلكتروني غير صالح')
        return v or ""
    
    @field_validator('phone')
    @classmethod
    def validate_phone(cls, v) -> bool:
        if v:
            v = v.strip()
            if len(v) > 20:
                raise ValueError('رقم الهاتف طويل جداً')
        return v or ""

class CustomerUpdate(BaseModel):
    name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    notes: Optional[str] = None
    family_id: Optional[str] = None
    code: Optional[str] = None
    price_tier: Optional[str] = None
    national_id: Optional[str] = None
    commercial_register: Optional[str] = None
    birthdate: Optional[str] = None
    customer_type: Optional[str] = None
    max_debt_limit: Optional[float] = None
    special_discount: Optional[float] = None

class CustomerResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    name: str
    phone: str
    email: str
    address: str
    notes: str
    code: str = ""
    family_id: str = ""
    family_name: str = ""
    price_tier: str = "retail"
    total_purchases: float = 0
    balance: float = 0  # رصيد الزبون (دين)
    created_at: str

# ============ SUPPLIER MODELS ============

class SupplierCreate(BaseModel):
    name: str
    phone: Optional[str] = Field(default="", max_length=40)  # p580-004
    email: Optional[str] = Field(default="", max_length=120)
    address: Optional[str] = Field(default="", max_length=500)
    notes: Optional[str] = Field(default="", max_length=1000)
    family_id: Optional[str] = None
    code: Optional[str] = Field(default="", max_length=40)  # كود المورد FR00001
    
    @field_validator('name')
    @classmethod
    def validate_name(cls, v) -> bool:
        if not v or not v.strip():
            raise ValueError('اسم المورد مطلوب')
        import re
        v = re.sub(r'<[^>]+>', '', v)
        v = v.strip()
        if len(v) > 255:
            raise ValueError('الاسم يجب ألا يتجاوز 255 حرف')
        return v

class SupplierUpdate(BaseModel):
    name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    notes: Optional[str] = None
    family_id: Optional[str] = None
    code: Optional[str] = None

class SupplierResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    name: str
    phone: str
    email: str
    address: str
    notes: str
    code: str = ""
    family_id: str = ""
    family_name: str = ""
    total_purchases: float = 0
    balance: float = 0  # رصيد المورد (دين لهم)
    created_at: str
