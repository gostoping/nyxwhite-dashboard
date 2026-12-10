-- 대표 지시(2026-12-10 "순서대로 돼야 되는 거 아니야? 고쳐줘"): 대본을 확정하면 감독을 바로 맡기던 장치가
-- 완전 자동 순서(대본 → 바이블 → 프롬프트)를 무시하고, 바이블이 비어 있어도 프롬프트 설계부터 시작했다.
-- 이제 감독을 바로 맡기지 않는 경우:
--   · 그 화가 완전 자동 진행 중(진행·일시정지) — 자동 진행이 바이블 다음에 감독을 넣는다
--   · 시리즈 바이블에 적용된 인물이 하나도 없음 — 바이블(대본에서 찾기 → 적용 → 인물 사진)이 먼저
-- 긴 씬 나누기처럼 이어 할 일이 정해진 확정(on_confirm)은 예전처럼 바로 맡긴다(이미 설계 중인 화의 이어 하기).
create or replace function public.nyx_script_on_confirm() returns trigger
language plpgsql security definer set search_path = public as $$
declare sid uuid;
begin
  if new.status = 'confirmed' and old.status is distinct from 'confirmed' then
    if new.on_confirm is not null then
      insert into public.pipeline_tasks (kind, episode_id, payload)
      values ('director', new.episode_id, coalesce(new.on_confirm->'payload', '{}'::jsonb) || jsonb_build_object('script_version_id', new.id));
      return null;
    end if;
    select series_id into sid from public.episodes where id = new.episode_id;
    if exists (select 1 from public.auto_runs r where r.status in ('running', 'paused') and new.episode_id = any(r.episode_ids)) then
      return null;   -- 완전 자동이 순서대로 맡긴다
    end if;
    if not exists (select 1 from public.bible_entries b join public.bible_versions v on v.entry_id = b.id and v.status = 'active'
                    where b.series_id = sid and b.category = 'character') then
      return null;   -- 바이블에 인물이 없으면 감독 설계를 미룬다(대표가 바이블 준비 뒤 제작 탭에서 시작)
    end if;
    if not exists (select 1 from public.pipeline_tasks t where t.kind = 'director' and t.episode_id = new.episode_id and t.status in ('queued', 'running')) then
      insert into public.pipeline_tasks (kind, episode_id, payload)
      values ('director', new.episode_id, jsonb_build_object('script_version_id', new.id));
    end if;
  end if;
  return null;
end $$;
