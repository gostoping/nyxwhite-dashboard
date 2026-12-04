-- 대표 요청(12/4): 예전 실패 알림 지우기(지우기 전 nyx_backup에 보관)
create schema if not exists nyx_backup;
create table if not exists nyx_backup.notifications_failed_20261204 as
  select * from public.notifications where title ilike '%실패%' and created_at < '2026-12-04 02:30:00+00';
delete from public.notifications where title ilike '%실패%' and created_at < '2026-12-04 02:30:00+00';
