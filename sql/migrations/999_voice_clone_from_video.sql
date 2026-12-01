-- 대표 결정(12/1): 영상이 나오면 그 인물 목소리를 자동으로 바이블에 저장하고, 그 목소리를 ElevenLabs에 복제해
-- 내레이션 보관함이 같은 목소리로 만든다. voice_src = 복제에 쓴 바이블 목소리 파일(대표가 다른 컷 목소리로 바꾸면 다시 복제).
alter table public.bible_versions add column if not exists voice_src text;

-- 인물 이름 → 동일인 대표 카드의 목소리 상태
create or replace function public.agent_voice_of(p_token text, p_episode uuid, p_name text) returns jsonb
language plpgsql security definer set search_path = public as $$
declare v_entry uuid; v_root uuid; r jsonb;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  select be.id into v_entry from public.bible_entries be join public.episodes e on e.series_id = be.series_id
   where e.id = p_episode and be.category = 'character'
     and (be.name = p_name or regexp_replace(be.name, '\s*\(.*?\)\s*', '', 'g') = regexp_replace(p_name, '\s*\(.*?\)\s*', '', 'g'))
   order by (be.name = p_name) desc limit 1;
  if v_entry is null then return null; end if;
  select coalesce(same_as, id) into v_root from public.bible_entries where id = v_entry;
  select jsonb_build_object('root', be.id, 'name', be.name, 'voice_id', bv.voice_id, 'voice_src', bv.voice_src, 'voice_path', bv.voice_path)
    into r from public.bible_entries be left join public.bible_versions bv on bv.entry_id = be.id and bv.status = 'active' where be.id = v_root;
  return r;
end $$;
revoke all on function public.agent_voice_of(text, uuid, text) from public;
grant execute on function public.agent_voice_of(text, uuid, text) to anon, authenticated;

-- 복제한 목소리를 동일인 카드 전부에
create or replace function public.agent_voice_set(p_token text, p_root uuid, p_voice_id text, p_src text) returns void
language plpgsql security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  update public.bible_versions v set voice_id = p_voice_id, voice_src = p_src
   where v.status = 'active' and v.entry_id in (select id from public.bible_entries where id = p_root or same_as = p_root);
end $$;
revoke all on function public.agent_voice_set(text, uuid, text, text) from public;
grant execute on function public.agent_voice_set(text, uuid, text, text) to anon, authenticated;

-- 저장돼 있던 목소리 파일이 사라진 경우(제작 초기화 등) 새 영상 목소리로 바꿔 넣는다
create or replace function public.agent_bible_voice_sample_force(p_token text, p_episode uuid, p_name text, p_path text) returns boolean
language plpgsql security definer set search_path = public as $$
declare v_entry uuid;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  select be.id into v_entry from public.bible_entries be join public.episodes e on e.series_id = be.series_id
   where e.id = p_episode and be.category = 'character'
     and (be.name = p_name or regexp_replace(be.name, '\s*\(.*?\)\s*', '', 'g') = regexp_replace(p_name, '\s*\(.*?\)\s*', '', 'g'))
   order by (be.name = p_name) desc limit 1;
  if v_entry is null then return false; end if;
  return public.nyx_set_voice_sample(v_entry, p_path, true);
end $$;
revoke all on function public.agent_bible_voice_sample_force(text, uuid, text, text) from public;
grant execute on function public.agent_bible_voice_sample_force(text, uuid, text, text) to anon, authenticated;
