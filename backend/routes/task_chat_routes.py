"""
Task Management & Internal Chat Routes
Collections: tasks, task_comments, chat_rooms, chat_messages
"""
from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime, timezone
import math
import uuid


def create_task_routes(db, get_current_user, get_tenant_admin) -> dict:
    from utils.permissions import create_cashier_block
    block_cashier = create_cashier_block(get_current_user)  # p531: /task-management hidden from cashier in UI
    router = APIRouter(prefix="/tasks", tags=["tasks"])

    class TaskCreate(BaseModel):
        # p585-005: unbounded titles/descriptions grew documents toward the
        # 16MB BSON cap (the P578-007 class).
        title_ar: str = Field(max_length=300)
        title_fr: str = Field(default="", max_length=300)
        description_ar: str = Field(default="", max_length=5000)
        description_fr: str = Field(default="", max_length=5000)
        task_type: str = "general"
        priority: str = "medium"
        due_date: Optional[str] = None
        assigned_to: Optional[str] = None

    _TASK_PRIORITIES = {"low", "medium", "high"}
    _TASK_STATUSES = {"pending", "in_progress", "completed"}

    async def _valid_assignee(uid):
        # p571-003: ghost assignees were stored verbatim.
        if uid is None:
            return
        u = await db.users.find_one({"id": uid, "is_active": {"$ne": False}},
                                    {"_id": 0, "id": 1})
        if not u:
            raise HTTPException(status_code=400, detail="المكلَّف غير موجود")

    def _valid_due(d):
        if d is None:
            return
        try:
            datetime.strptime(d, "%Y-%m-%d")
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="تاريخ الاستحقاق غير صالح")

    @router.post("")
    async def create_task(data: TaskCreate, user: dict = Depends(block_cashier)):  # p531
        if not (data.title_ar or "").strip():
            raise HTTPException(status_code=400, detail="عنوان المهمة مطلوب")
        # p571-003: bogus priorities and garbage due dates were stored.
        if data.priority not in _TASK_PRIORITIES:
            raise HTTPException(status_code=400, detail="أولوية غير صالحة")
        if not isinstance(data.task_type, str) or not data.task_type.strip() or len(data.task_type) > 50:
            raise HTTPException(status_code=400, detail="نوع المهمة غير صالح")
        _valid_due(data.due_date)
        await _valid_assignee(data.assigned_to)
        from services.code_generator import next_code
        task_number = await next_code(db, "tasks", "TASK-", 4, False, field="task_number")
        task = {
            "id": str(uuid.uuid4()),
            "task_number": task_number,
            **data.dict(),
            "status": "pending",
            "progress": 0,
            "created_by": user.get("name", user.get("email", "")),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        await db.tasks.insert_one(task)
        task.pop("_id", None)
        return task

    @router.get("")
    async def get_tasks(
        status: Optional[str] = None,
        priority: Optional[str] = None,
        assigned_to: Optional[str] = None,
        user: dict = Depends(block_cashier)  # p531
    ):
        query = {}
        if status:
            query["status"] = status
        if priority:
            query["priority"] = priority
        if assigned_to:
            query["assigned_to"] = assigned_to
        return await db.tasks.find(query, {"_id": 0}).sort("created_at", -1).to_list(200)

    @router.get("/{task_id}")
    async def get_task(task_id: str, user: dict = Depends(block_cashier)):  # p531
        task = await db.tasks.find_one({"id": task_id}, {"_id": 0})
        if not task:
            raise HTTPException(status_code=404, detail="المهمة غير موجودة")
        comments = await db.task_comments.find({"task_id": task_id}, {"_id": 0}).sort("created_at", -1).to_list(100)
        task["comments"] = comments
        return task

    # p571-003: updatable business fields. task_number/created_by/id are
    # system-owned and unwritable.
    _TASK_UPDATABLE = {"title_ar", "title_fr", "description_ar", "description_fr",
                       "task_type", "priority", "due_date", "assigned_to",
                       "status", "progress"}

    @router.put("/{task_id}")
    async def update_task(task_id: str, data: dict, user: dict = Depends(block_cashier)):  # p531
        task = await db.tasks.find_one({"id": task_id}, {"_id": 0, "id": 1})
        if not task:  # p531: no phantom-200 on unknown task id
            raise HTTPException(status_code=404, detail="المهمة غير موجودة")
        # p571-003: the raw $set accepted bogus statuses, NaN/out-of-range
        # progress, and overwrote system fields (task_number, created_by).
        clean = {k: v for k, v in data.items() if k in _TASK_UPDATABLE}
        if "title_ar" in clean and not (clean["title_ar"] or "").strip():
            raise HTTPException(status_code=400, detail="عنوان المهمة مطلوب")
        # p585-005: same caps as POST — the raw-dict PUT bypassed them.
        for key in ("title_ar", "title_fr"):
            if key in clean and len(str(clean[key])) > 300:
                raise HTTPException(status_code=400, detail="العنوان طويل جداً")
        for key in ("description_ar", "description_fr"):
            if key in clean and len(str(clean[key])) > 5000:
                raise HTTPException(status_code=400, detail="الوصف طويل جداً")
        if "status" in clean and clean["status"] not in _TASK_STATUSES:
            raise HTTPException(status_code=400, detail="حالة غير صالحة")
        if "priority" in clean and clean["priority"] not in _TASK_PRIORITIES:
            raise HTTPException(status_code=400, detail="أولوية غير صالحة")
        if "task_type" in clean and (not isinstance(clean["task_type"], str)
                                     or not clean["task_type"].strip()
                                     or len(clean["task_type"]) > 50):
            raise HTTPException(status_code=400, detail="نوع المهمة غير صالح")
        if "progress" in clean:
            try:
                prog = float(clean["progress"])
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="نسبة الإنجاز غير صالحة")
            if not math.isfinite(prog) or not 0 <= prog <= 100:
                raise HTTPException(status_code=400, detail="نسبة الإنجاز يجب أن تكون بين 0 و100")
            clean["progress"] = prog
        if "due_date" in clean:
            _valid_due(clean["due_date"])
        if "assigned_to" in clean:
            await _valid_assignee(clean["assigned_to"])
        clean["updated_at"] = datetime.now(timezone.utc).isoformat()
        await db.tasks.update_one({"id": task_id}, {"$set": clean})
        return await db.tasks.find_one({"id": task_id}, {"_id": 0})

    @router.delete("/{task_id}")
    async def delete_task(task_id: str, admin: dict = Depends(get_tenant_admin)):
        res = await db.tasks.delete_one({"id": task_id})
        if res.deleted_count == 0:  # p531
            raise HTTPException(status_code=404, detail="المهمة غير موجودة")
        await db.task_comments.delete_many({"task_id": task_id})
        return {"message": "تم حذف المهمة"}

    @router.post("/{task_id}/comments")
    async def add_comment(task_id: str, data: dict, user: dict = Depends(block_cashier)):  # p531
        task = await db.tasks.find_one({"id": task_id}, {"_id": 0, "id": 1})
        if not task:
            raise HTTPException(status_code=404, detail="المهمة غير موجودة")
        content = data.get("content")  # p611-005: type wall (same class)
        if not isinstance(content, str):
            raise HTTPException(status_code=400, detail="نوع التعليق غير صالح")
        content = content.strip()
        if not content:
            raise HTTPException(status_code=400, detail="التعليق فارغ")
        if len(content) > 5000:  # p578-007
            raise HTTPException(status_code=400, detail="التعليق طويل جداً")
        comment = {
            "id": str(uuid.uuid4()),
            "task_id": task_id,
            "user_id": user.get("id", ""),
            "user_name": user.get("name", user.get("email", "")),
            "content": content,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        await db.task_comments.insert_one(comment)
        comment.pop("_id", None)
        return comment

    @router.get("/stats/summary")
    async def get_task_stats(user: dict = Depends(block_cashier)):  # p531
        total = await db.tasks.count_documents({})
        pending = await db.tasks.count_documents({"status": "pending"})
        in_progress = await db.tasks.count_documents({"status": "in_progress"})
        completed = await db.tasks.count_documents({"status": "completed"})
        return {"total": total, "pending": pending, "in_progress": in_progress, "completed": completed}

    return router


def create_chat_routes(db, get_current_user) -> dict:
    from utils.permissions import create_cashier_block
    block_cashier = create_cashier_block(get_current_user)  # p531: /internal-chat hidden from cashier in UI
    router = APIRouter(prefix="/chat", tags=["chat"])

    async def _member_room(room_id: str, uid: str) -> dict:
        """Room must exist and the caller must be a member/creator."""
        room = await db.chat_rooms.find_one({"id": room_id}, {"_id": 0})
        # p625-007: only a Mongo ARRAY is a member list. A legacy STRING made
        # Python do substring matching ("user" in "victim-user") and leaked
        # the room; a dict/list-of-dicts is not an ACL either.
        raw_members = room.get("members") if room else []
        members = raw_members if isinstance(raw_members, list) else []
        members = [m for m in members if isinstance(m, str)]
        if not room or (uid not in members and uid != room.get("created_by")):
            raise HTTPException(status_code=404, detail="الغرفة غير موجودة")
        return room

    @router.post("/rooms")
    async def create_room(data: dict, user: dict = Depends(block_cashier)):  # p531
        raw_members = data.get("members", [])
        if not isinstance(raw_members, list) or len(raw_members) > 100:
            raise HTTPException(status_code=400, detail="قائمة أعضاء الغرفة غير صالحة")
        if any(not isinstance(m, str) or not m or len(m) > 100 for m in raw_members):
            raise HTTPException(status_code=400, detail="عضو الغرفة غير صالح")
        members = list(dict.fromkeys([user.get("id")] + raw_members))
        others = [m for m in members if m != user.get("id")]
        if others:  # p550: rooms may only contain real active users of THIS tenant
            valid = await db.users.find(
                {"id": {"$in": others}, "is_active": {"$ne": False}}, {"_id": 0, "id": 1}
            ).to_list(None)
            valid_ids = {u.get("id") for u in valid}
            if any(m not in valid_ids for m in others):
                raise HTTPException(status_code=400, detail="عضو الغرفة غير موجود")
        name_ar = data.get("name_ar", "غرفة جديدة")
        name_fr = data.get("name_fr", "")
        # p611-005: raw dict values — a LIST name passed len(str(...)) and was
        # stored as a list; non-strings are rejected before any storage.
        if not isinstance(name_ar, str) or not isinstance(name_fr, str):
            raise HTTPException(status_code=400, detail="اسم الغرفة غير صالح")
        if len(str(name_ar)) > 200 or len(str(name_fr)) > 200:  # p578-007
            raise HTTPException(status_code=400, detail="اسم الغرفة طويل جداً")
        room = {
            "id": str(uuid.uuid4()),
            "name_ar": name_ar,
            "name_fr": name_fr,
            "members": members,
            "created_by": user.get("id", ""),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        await db.chat_rooms.insert_one(room)
        room.pop("_id", None)
        return room

    @router.get("/rooms")
    async def get_rooms(user: dict = Depends(block_cashier)):  # p531
        uid = user.get("id", "")
        rooms = await db.chat_rooms.find(
            {"$or": [{"members": uid}, {"created_by": uid}]}, {"_id": 0}
        ).to_list(50)
        for room in rooms:
            last = await db.chat_messages.find({"room_id": room["id"]}, {"_id": 0}).sort("created_at", -1).limit(1).to_list(1)
            room["last_message"] = last[0] if last else None
            room["unread"] = await db.chat_messages.count_documents({
                "room_id": room["id"],
                "read_by": {"$nin": [uid]},
            })
        return rooms

    @router.get("/rooms/{room_id}/messages")
    async def get_messages(room_id: str, limit: int = Query(50, ge=1, le=200), user: dict = Depends(block_cashier)):  # p531 / p571-007: negative limits crashed pymongo with a 500
        uid = user.get("id", "")
        await _member_room(room_id, uid)
        # p550: fetching the thread IS the read receipt — the unread badge used
        # to stay >0 forever because nothing ever added the reader to read_by.
        await db.chat_messages.update_many(
            {"room_id": room_id, "read_by": {"$nin": [uid]}},
            {"$addToSet": {"read_by": uid}}
        )
        return await db.chat_messages.find(
            {"room_id": room_id}, {"_id": 0}
        ).sort("created_at", -1).limit(limit).to_list(limit)

    @router.post("/rooms/{room_id}/messages")
    async def send_message(room_id: str, data: dict, user: dict = Depends(block_cashier)):  # p531
        await _member_room(room_id, user.get("id", ""))
        # p611-005: content=123/list/dict crashed .strip() with AttributeError
        # (500) — wall the type before touching it.
        content = data.get("content")
        if not isinstance(content, str):
            raise HTTPException(status_code=400, detail="نوع الرسالة غير صالح")
        content = content.strip()
        if not content:
            raise HTTPException(status_code=400, detail="الرسالة فارغة")
        if len(content) > 5000:  # p578-007
            raise HTTPException(status_code=400, detail="الرسالة طويلة جداً")
        msg = {
            "id": str(uuid.uuid4()),
            "room_id": room_id,
            "user_id": user.get("id", ""),
            "user_name": user.get("name", user.get("email", "")),
            "content": content,
            "read_by": [user.get("id", "")],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        await db.chat_messages.insert_one(msg)
        msg.pop("_id", None)
        return msg

    return router
