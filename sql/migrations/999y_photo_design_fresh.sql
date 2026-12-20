-- 고쳐쓰기에서 '사진 후보 새로 만들기'(대표 요청 2026-12-20): 예전 사진을 참고로 넣지 않고 새 묘사로만 만든다
alter table public.photo_designs add column if not exists fresh boolean not null default false;
notify pgrst, 'reload schema';
