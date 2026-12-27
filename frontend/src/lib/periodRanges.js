export const localDateKey = (value = new Date()) => {
  const d = value instanceof Date ? value : new Date(value);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
};

// Inclusive local calendar range. end is exclusive for server timestamps.
export const periodBounds = (preset, from = '', to = '', now = new Date()) => {
  const dayStart = (d) => { const x = new Date(d); x.setHours(0, 0, 0, 0); return x; };
  const addDays = (d, n) => { const x = new Date(d); x.setDate(x.getDate() + n); return x; };
  let start;
  let end;
  if (preset === 'today') {
    start = dayStart(now);
    end = addDays(start, 1);
  } else if (preset === 'yesterday') {
    end = dayStart(now);
    start = addDays(end, -1);
  } else if (preset === 'week') {
    start = dayStart(addDays(now, -6));
    end = addDays(dayStart(now), 1);
  } else if (preset === 'month') {
    // p670: month-to-date (1st of local month through today), never future days.
    start = new Date(now.getFullYear(), now.getMonth(), 1, 0, 0, 0, 0);
    end = addDays(dayStart(now), 1);
  } else if (preset === 'custom') {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(from || '') || !/^\d{4}-\d{2}-\d{2}$/.test(to || '')) {
      throw new Error('اختر تاريخ البداية وتاريخ النهاية');
    }
    const fp = from.split('-').map(Number);
    const tp = to.split('-').map(Number);
    start = new Date(fp[0], fp[1] - 1, fp[2], 0, 0, 0, 0);
    end = new Date(tp[0], tp[1] - 1, tp[2] + 1, 0, 0, 0, 0);
    if (start >= end || isNaN(start.getTime()) || isNaN(end.getTime())) {
      throw new Error('تاريخ النهاية يجب أن يكون بعد تاريخ البداية');
    }
  } else {
    throw new Error('فترة غير معروفة');
  }
  return {
    start,
    end,
    fromKey: localDateKey(start),
    toKey: localDateKey(new Date(end.getTime() - 1)),
  };
};
