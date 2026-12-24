-- 대본 수정본 올리기(대표 요청 2026-12-24 "대본 원고에 수정본을 파일로 올릴 수 있게 하고 수정된 내용이 반영되게"):
-- 수정본으로 확정한 대본(on_confirm.skip = true)은 감독에게 화 전체 설계를 바로 맡기지 않는다.
-- 이미 만든 영상이 있는 화는 '바뀐 씬만 다시 만들기'(자동 실행이 예전 대본과 씬별로 비교해 바뀐 씬만 다시 설계)로,
-- 아직 컷이 없는 화는 제작 탭·자동 실행에서 평소처럼 시작한다. 22화를 한꺼번에 고쳐도 감독 일이 22개 쌓이지 않게.
create or replace function public.nyx_script_on_confirm() returns trigger
language plpgsql security definer set search_path = public as $$
declare sid uuid;
begin
  if new.status = 'confirmed' and old.status is distinct from 'confirmed' then
    if coalesce(new.on_confirm->>'skip', '') = 'true' then
      return null;   -- 수정본: 화 전체 설계를 바로 맡기지 않음
    end if;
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
notify pgrst, 'reload schema';
