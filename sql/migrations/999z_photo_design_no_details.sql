-- 기준 사진을 세부 메모(화별 의상·소품)는 빼고 만들기(대표 요청 2026-12-20: 서윤 기준 사진은 안경 없이)
alter table public.photo_designs add column if not exists no_details boolean not null default false;
notify pgrst, 'reload schema';
