-- 새 주인용 기본 구조 파일을 뽑아 둘 상자(주인만 읽기). 데이터·키는 담지 않는다.
create table if not exists public.nyx_schema_dump (
  id bigserial primary key,
  name text not null,
  body text not null,
  created_at timestamptz not null default now()
);
alter table public.nyx_schema_dump enable row level security;
drop policy if exists nyx_schema_dump_owner_read on public.nyx_schema_dump;
create policy nyx_schema_dump_owner_read on public.nyx_schema_dump for select to authenticated using (public.nyx_is_owner());
revoke all on public.nyx_schema_dump from anon;
grant select on public.nyx_schema_dump to authenticated;
