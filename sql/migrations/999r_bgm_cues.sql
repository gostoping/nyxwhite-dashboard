-- 대표 지시(2026-12-11): 감독이 작가 대본을 보고 씬마다 어울리는 배경음악을, 앞뒤 씬이 이어지고 고조되는 흐름으로 설계 →
-- 제작 때 곡을 만들어 두고(ElevenLabs Music v2) → 자동 조립·편집실에서 씬 위치에 맞춰 음악 줄에 넣는다.
-- 큐 하나 = 같은 음악이 이어지는 씬 묶음(예: S#1~2 "웅장한 부" → S#3~4 "모욕·추락"). 화 전체 공통 악기·조성(palette)은 episode 단위로 함께 저장.
create table if not exists public.bgm_cues (
  id          uuid primary key default gen_random_uuid(),
  episode_id  uuid not null references public.episodes(id) on delete cascade,
  script_version_id uuid,
  cue_no      int not null,
  scene_from  int not null,
  scene_to    int not null,
  title       text,                  -- 한국어 짧은 이름(대표용)
  mood        text,                  -- 한국어 설명: 분위기·고조
  intensity   int,                   -- 1~10(고조 곡선)
  transition  text,                  -- 앞 큐에서 넘어오는 방식: crossfade / hit / silence / continue
  prompt_en   text,                  -- ElevenLabs 프롬프트(화 공통 palette 포함)
  gain        numeric default 0.35,  -- 대사 밑에 깔 크기
  seconds     int,                   -- 만들 길이(씬 길이 + 여유)
  palette     text,                  -- 화 전체 공통 악기·조성·템포(연결성)
  status      text not null default 'planned' check (status in ('planned', 'making', 'ready', 'failed', 'skip')),
  path        text,                  -- takes 저장소 mp3
  error       text,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);
create index if not exists bgm_cues_ep on public.bgm_cues(episode_id, cue_no);
alter table public.bgm_cues enable row level security;
drop policy if exists nyx_read on public.bgm_cues;
drop policy if exists nyx_owner on public.bgm_cues;
create policy nyx_read on public.bgm_cues for select to authenticated using (public.nyx_is_member());
create policy nyx_owner on public.bgm_cues for all to authenticated using (public.nyx_is_owner()) with check (public.nyx_is_owner());
grant select, insert, update, delete on public.bgm_cues to authenticated;

-- 에이전트: 화의 음악 큐를 새로 저장(예전 큐는 지움 — 만든 곡 파일은 저장소에 남음)
create or replace function public.agent_bgm_save_plan(p_token text, p_episode uuid, p_version uuid, p_cues jsonb) returns int
language plpgsql security definer set search_path = public as $$
declare n int;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  delete from public.bgm_cues where episode_id = p_episode;
  insert into public.bgm_cues (episode_id, script_version_id, cue_no, scene_from, scene_to, title, mood, intensity, transition, prompt_en, gain, seconds, palette)
  select p_episode, p_version, (c->>'cue_no')::int, (c->>'scene_from')::int, (c->>'scene_to')::int, left(c->>'title', 80), left(c->>'mood', 600),
         nullif(c->>'intensity', '')::int, left(c->>'transition', 20), left(c->>'prompt_en', 1800), coalesce(nullif(c->>'gain', '')::numeric, 0.35),
         nullif(c->>'seconds', '')::int, left(c->>'palette', 600)
    from jsonb_array_elements(p_cues) c;
  get diagnostics n = row_count;
  return n;
end $$;

create or replace function public.agent_bgm_cues(p_token text, p_episode uuid) returns jsonb
language plpgsql security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  return coalesce((select jsonb_agg(to_jsonb(b) order by b.cue_no) from public.bgm_cues b where b.episode_id = p_episode), '[]'::jsonb);
end $$;

create or replace function public.agent_bgm_cue_set(p_token text, p_id uuid, p jsonb) returns void
language plpgsql security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  update public.bgm_cues set status = coalesce(p->>'status', status), path = coalesce(p->>'path', path), error = left(p->>'error', 500),
         seconds = coalesce(nullif(p->>'seconds', '')::int, seconds), updated_at = now() where id = p_id;
end $$;
grant execute on function public.agent_bgm_save_plan(text, uuid, uuid, jsonb), public.agent_bgm_cues(text, uuid), public.agent_bgm_cue_set(text, uuid, jsonb) to anon, authenticated;

-- 새 작업 종류: 감독 배경음악 설계·만들기
alter table public.pipeline_tasks drop constraint if exists pipeline_tasks_kind_check;
alter table public.pipeline_tasks add constraint pipeline_tasks_kind_check
  check (kind in ('writers_room','director','prep_cut','generate','store','video_review','bgm','voice_design','voice_save','voice_cast',
                  'assemble','edit_command','photo_design','photo_set','bible_extract','photo_describe','bible_place','bible_prompt','api_check','bible_suggest','upscale',
                  'coord_review','cut_review','balance_check','narration','song_analyze','gpt_cast','auto_run','bgm_plan','bgm_make'));
