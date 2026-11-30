-- 부드러운 연결 레벨업 + 재제작 승인 요청 (대표 지시 2026-11-30)
-- 대표: "화면이 부드럽게 넘어가는 것이 감독에게 가장 중요한 덕목. 화면을 보면서 이질감이 들지 않아야 한다."
-- 1화 1·2씬(1.48.0)에서 나온 실수: S#1 끝 린(H)은 왼쪽·아래를 보는데 '눈동자 매치컷'으로 이어진 S#2 첫 쇼트 린(A1)은 오른쪽 문을 봄,
--   S#3은 'S#2의 MCU에서 넘어온다'고 적혀 있었지만 다시 설계된 S#2는 넓은 화면으로 끝남(앞 씬의 실제 마지막 화면을 보지 않음).
-- 1) 재제작 승인 요청 표: 그래도 실수가 나서 다시 만들어야 하면 홈·제작·편집·지시 탭에 띄우고 알림으로 승인을 요청한다(대표 승인 전에는 만들지 않음).
-- 2) 씬 연출 계획 부분 고치기(앞뒤 씬 이어받기 문장이 실제 화면과 맞게).
-- 3) 직원 지침(감독·작가실·대본감수자·영상감수자·감정감수자·코디네이터·평가자)에 이번 기준을 덧붙이고, 모든 시리즈 공통 교훈으로 바로 적용.

create table if not exists public.remake_requests (
  id          uuid primary key default gen_random_uuid(),
  episode_id  uuid references public.episodes(id) on delete cascade,
  cut_id      uuid references public.production_cuts(id) on delete cascade,
  scene_no    int,
  code        text,
  source      text not null default '감수',          -- 연결 점검(감독) / 영상 감수(재시도 소진) / 편집실 흐름 감수
  kind        text not null default 'continuity',    -- continuity(연결) / quality(화면 결함) / flow(흐름)
  reason      text not null,                         -- 무엇이 왜 문제인지(대표용)
  fix         text,                                  -- 감독에게 보낼 보완 요청
  est_usd     numeric,
  status      text not null default 'pending' check (status in ('pending', 'approved', 'dismissed', 'done')),
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  decided_at  timestamptz
);
create index if not exists remake_requests_open on public.remake_requests(status, created_at desc);
create index if not exists remake_requests_cut on public.remake_requests(cut_id, status);

alter table public.remake_requests enable row level security;
drop policy if exists nyx_read on public.remake_requests;
drop policy if exists nyx_owner on public.remake_requests;
create policy nyx_read on public.remake_requests for select to authenticated using (public.nyx_is_member());
create policy nyx_owner on public.remake_requests for all to authenticated using (public.nyx_is_owner()) with check (public.nyx_is_owner());
grant select, insert, update, delete on public.remake_requests to authenticated;

-- 에이전트: 재제작 승인 요청(같은 컷·같은 종류의 대기 요청이 있으면 내용을 덧붙임) + 알림
create or replace function public.agent_request_remake(p_token text, p jsonb) returns uuid
language plpgsql security definer set search_path = public as $$
declare v_dev uuid := public.nyx_agent_device(p_token); v_id uuid; v_cut uuid := nullif(p->>'cut_id', '')::uuid;
  v_kind text := coalesce(nullif(p->>'kind', ''), 'continuity'); v_code text; v_ep uuid; v_sc int; v_usd numeric; v_epno int;
begin
  if v_dev is null then raise exception 'invalid agent token'; end if;
  select c.code, c.episode_id, c.scene_no, c.est_usd into v_code, v_ep, v_sc, v_usd from public.production_cuts c where c.id = v_cut;
  v_code := coalesce(v_code, p->>'code'); v_ep := coalesce(v_ep, nullif(p->>'episode_id', '')::uuid); v_sc := coalesce(v_sc, nullif(p->>'scene_no', '')::int);
  select id into v_id from public.remake_requests
   where cut_id is not distinct from v_cut and kind = v_kind and status = 'pending' limit 1;
  if v_id is not null then
    update public.remake_requests set
      reason = left(case when position(coalesce(p->>'reason', '') in reason) > 0 then reason else reason || ' / ' || coalesce(p->>'reason', '') end, 1500),
      fix = coalesce(nullif(p->>'fix', ''), fix), source = case when position(coalesce(p->>'source', '') in source) > 0 then source else source || '·' || coalesce(p->>'source', '') end,
      updated_at = now()
    where id = v_id;
    return v_id;
  end if;
  insert into public.remake_requests (episode_id, cut_id, scene_no, code, source, kind, reason, fix, est_usd)
  values (v_ep, v_cut, v_sc, v_code, coalesce(nullif(p->>'source', ''), '감수'), v_kind, left(coalesce(p->>'reason', '다시 만들어야 합니다'), 1500),
          left(p->>'fix', 2000), coalesce((p->>'est_usd')::numeric, v_usd))
  returning id into v_id;
  select number into v_epno from public.episodes where id = v_ep;
  begin
    insert into public.notifications (title, body, level, link_tab)
    values (left('재제작 승인 필요 · ' || coalesce(v_epno::text || '화 ', '') || coalesce(v_code, ''), 120),
            left(coalesce(p->>'reason', '') || ' — 제작·편집·지시 탭에서 보고 승인해 주세요(승인 전에는 다시 만들지 않습니다)', 500), 'warning', 'directives');
  exception when others then null;
  end;
  perform public.nyx_log('평가자', '재제작 승인 요청: ' || coalesce(v_code, '') || ' — ' || left(coalesce(p->>'reason', ''), 80), v_id, v_dev);
  return v_id;
end $$;
revoke all on function public.agent_request_remake(text, jsonb) from public;
grant execute on function public.agent_request_remake(text, jsonb) to anon, authenticated;

-- 승인한 요청은 그 컷이 다시 통과하면 '끝'으로
create or replace function public.nyx_remake_done() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if new.status = 'passed' and old.status is distinct from 'passed' then
    update public.remake_requests set status = 'done', updated_at = now() where cut_id = new.id and status = 'approved';
  end if;
  return new;
end $$;
drop trigger if exists nyx_remake_done on public.production_cuts;
create trigger nyx_remake_done after update of status on public.production_cuts for each row execute function public.nyx_remake_done();

-- 에이전트: 씬 연출 계획 일부만 고치기(앞 씬에서·다음 씬으로 등)
create or replace function public.agent_set_scene_plan(p_token text, p_episode uuid, p_scene int, p_plan jsonb) returns void
language plpgsql security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  if jsonb_typeof(p_plan) <> 'object' then return; end if;
  insert into public.scene_packages (episode_id, scene_no, plan) values (p_episode, p_scene, p_plan)
  on conflict (episode_id, scene_no) do update set plan = coalesce(scene_packages.plan, '{}'::jsonb) || excluded.plan, updated_at = now();
end $$;
revoke all on function public.agent_set_scene_plan(text, uuid, int, jsonb) from public;
grant execute on function public.agent_set_scene_plan(text, uuid, int, jsonb) to anon, authenticated;

-- 직원 지침에 이번 기준을 덧붙인다(이미 붙었으면 건너뜀, 지금 지침은 이전 버전으로 보관)
do $r$
declare r record; s uuid; g record;
  v_mark constant text := '[부드러운 연결 — 대표 기준 1순위 (2026-11-30)]';
begin
  for r in select * from (values
('감독', $t$
■ 화면이 부드럽게 넘어가는 것이 감독의 가장 중요한 덕목이다. 보는 사람이 이질감을 느끼면 안 된다. 다양한 구도·각도(명감독 연출)는 연결을 해치지 않는 범위 안에서만.
■ 매치컷(눈·손·형태·움직임): 다음 쇼트 첫 프레임은 앞 쇼트 마지막 프레임과 맞추는 대상의 화면 위치·크기·향하는 방향(시선 좌우·위아래, 고개 각도)·움직임 방향이 같다. 바뀌는 건 인물 단계·시간·장소·색뿐. 대본이 방향을 다르게 적었어도 매치컷이면 앞 쇼트 끝에 맞춘다.
■ 씬 경계는 앞 씬의 '실제 마지막 화면'(덮는 쇼트가 끝을 덮으면 그 쇼트)과 다음 씬의 '실제 첫 화면' 기준. 옛 설계·대본 설명을 베끼지 않는다. 앞뒤 씬이 이미 만들어졌으면 이쪽이 맞춘다.
■ 이어지는 두 쇼트가 두 단계 넘게 크게 바뀌면(로우↔하이앵글, 와이드↔ECU, 뒤↔앞) 동작·시선·소리(J컷·L컷) 연결 장치를 반드시 적고, 없으면 한 단계만 바꾼다. 넓은 화면 두 개가 씬 경계에서 연달아 오지 않게.
■ 그래도 이미 만든 영상을 다시 만들어야 하면 스스로 만들지 않고 '재제작 승인 요청'을 올린다(대표 승인 뒤 생성).$t$),
('작가실', $t$
■ 씬과 씬을 잇는 장치(눈동자 매치·동작 이어 붙이기·소리 먼저)를 대본에 적을 때, 다음 씬 첫 줄의 시선·고개 방향·화면 위치를 앞 씬 마지막 줄과 같게 적는다(예: 앞 씬 끝 '고개 왼쪽·시선 바닥' → 다음 씬 시작도 '왼쪽 아래를 보다가', 방향 전환은 그 뒤에).
■ '위치·시선' 줄에서 매치컷 대상의 방향이 앞뒤로 반대가 되지 않게 한다. 감정선은 그대로, 연결 문장만 맞춘다.$t$),
('대본감수자', $t$
■ 컷 설계 감수 때 씬 경계를 따로 본다: 씬 연출 계획의 '앞 씬에서·다음 씬으로'가 앞뒤 씬의 실제 마지막·첫 화면(지금 설계)과 맞는가, 매치컷이면 맞추는 대상의 시선·고개 방향·화면 위치가 같은가.
■ 맞지 않으면 종류 '씬 경계 연결'로 감독에게 고칠 곳을 적는다.$t$),
('영상감수자', $t$
■ 이어 볼 때 이질감이 없는가가 1순위다. 앞 클립 마지막 장면과 다음 클립 첫 장면(씬 경계 포함)의 시선 방향·고개 각도·화면 위치·크기·빛 방향이 튀면 '연결'로 지적한다.
■ 매치컷이 방향이 반대거나 위치가 어긋나면, 크기·각도가 이유 없이 두 단계 넘게 점프하면, 넓은 화면이 연달아 와 점프컷처럼 보이면 remake=true와 맞출 기준 프레임(어느 쪽 무엇에 맞출지)을 구체적으로 적는다.
■ 다시 만드는 것은 대표 승인 뒤에만 한다(재제작 승인 요청으로 올라감).$t$),
('감정감수자', $t$
■ 씬 경계에서 소리·감정 온도가 뚝 끊기지 않는가(앞 씬 소리를 0.3~0.5초 먼저 넘기는 J컷·L컷, 정적의 길이). 감정이 튀는 경계는 '연결'로 지적하고 편집으로 고칠 수 있으면 edit_fix에 적는다.$t$),
('코디네이터', $t$
■ 장면 사진(첫 장면)은 화면이 이어지는 기준이다: 매치컷 쇼트의 첫 장면 사진은 앞 쇼트 끝 장면과 인물의 화면 위치·크기·시선·고개 방향이 같게, 빛 방향·색은 씬 계획대로 만든다. 다르면 영상 전에 사진부터 다시.$t$),
('평가자', $t$
■ 연결 이질감(매치컷 방향 반대·씬 경계 불일치·이유 없는 크기·각도 점프)은 '치명' 교훈으로 바로 적용 중에 올리고, 원인이 있는 사람(감독·작가실·대본감수자·코디네이터)에게 준다.
■ 다시 만들어야 하는 컷은 재제작 승인 요청으로 대표에게 올린다: 무엇이 왜 이질적인지, 무엇에 맞춰 다시 만들지, 예상 비용.$t$)
  ) as t(name, add_text) loop
    select id into s from public.staff where name = r.name limit 1;
    if s is null then continue; end if;
    select * into g from public.staff_guidelines where staff_id = s and status = 'active' order by version_no desc limit 1;
    if g.id is null then
      select * into g from public.staff_guidelines where staff_id = s order by version_no desc limit 1;
    end if;
    if g.id is not null and position(v_mark in g.content) > 0 then continue; end if;
    update public.staff_guidelines set status = 'retired' where staff_id = s and status = 'active';
    insert into public.staff_guidelines (staff_id, version_no, content, change_reason, status, proposed_by, decided_by, decided_at)
    values (s, coalesce((select max(version_no) from public.staff_guidelines where staff_id = s), 0) + 1,
            coalesce(g.content, '') || E'\n\n' || v_mark || r.add_text,
            '대표 지시(2026-11-30): 화면이 부드럽게 넘어가는 것이 1순위 — 1화 1·2씬 매치컷 방향 반대·씬 경계 불일치 재발 방지', 'active', 'owner', 'owner', now());
  end loop;
end
$r$;

-- 모든 시리즈 공통 교훈(바로 적용 중)
insert into public.director_lessons (series_id, fingerprint, category, problem, rule, bad_example, good_example, related, sources, cut_refs, status, targets)
select null, x.fp, 'continuity', x.problem, x.rule, x.bad, x.good, '{}', array['대표', '평가자'], array['E01-S01-C06', 'E01-S02-C01', 'E01-S03-C01'], 'active', x.targets
from (values
  ('smooth:match-cut-gaze',
   '눈동자 매치컷인데 앞 쇼트 끝(고개 왼쪽·시선 바닥)과 다음 쇼트 시작(3/4 각도로 오른쪽 문을 봄)의 방향이 반대라 화면이 튐',
   '매치컷은 맞추는 대상의 화면 위치·크기·시선/고개 방향·움직임 방향을 앞 쇼트 마지막 프레임과 똑같이 하고, 방향 전환은 매치 뒤 쇼트 안에서 천천히 한다',
   'S#1 끝: 린(H) 고개 왼쪽·시선 바닥 → S#2 시작: 린(A1) 3/4 각도, 오른쪽 심사실 문을 봄',
   'S#2 시작: 린(A1) 눈이 같은 자리에서 왼쪽 아래를 보다가, 눈을 깜빡이며 천천히 오른쪽 문으로 시선을 옮긴다',
   array['감독', '작가실', '대본감수자', '코디네이터']),
  ('smooth:scene-handoff-actual',
   '다음 씬의 앞 씬에서(이어받기)가 앞 씬의 옛 설계(MCU)를 적고 있었는데, 다시 설계된 앞 씬은 넓은 화면으로 끝남',
   '씬 경계는 앞 씬의 실제 마지막 화면(끝을 덮는 쇼트 포함)과 다음 씬의 실제 첫 화면을 보고 적는다. 한쪽 씬을 다시 설계하면 맞닿은 씬의 이어받기도 다시 맞춘다',
   'S#3 앞 씬에서: S#2 MCU에서 하드컷 (실제 S#2 끝은 복도 하이앵글 와이드)',
   'S#3 앞 씬에서: S#2 마지막 복도 와이드의 닫힌 문 → 문 안쪽으로 한 단계 가까운 화면',
   array['감독', '대본감수자']),
  ('smooth:size-angle-jump',
   '이어지는 쇼트가 로우앵글 뒷모습 → 손목 ECU → 하이앵글 바닥처럼 크게 바뀌어 연결 장치가 없으면 이질감이 생김',
   '이어지는 두 쇼트가 두 단계 넘게 바뀌면 동작·시선·소리(J컷·L컷) 연결 장치를 staging.connect에 적고, 없으면 한 단계만 바꾼다',
   null, null, array['감독', '영상감수자'])
) as x(fp, problem, rule, bad, good, targets)
where not exists (select 1 from public.director_lessons d where d.series_id is null and d.fingerprint = x.fp);
