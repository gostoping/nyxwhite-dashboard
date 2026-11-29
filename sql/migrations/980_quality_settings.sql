-- 품질 개선(대표 승인 2026-11-30, EP02 수준 목표):
-- ⑥ 생성 뒤 영상 감수는 늘 하고(auto_video_review), 불합격이면 자동 재시도 2번(두 번째는 지시서의 대체 쇼트), 그래도 안 되면 가장 점수 높은 테이크를 쓰고 대표에게 알림
-- ⑤ 장면 사진 점검(photo_check): 첫 장면 사진의 인원수·팔다리·손에 든 것·자세를 영상 만들기 전에 확인, 틀리면 사진부터 다시(최대 2번)
-- 설계 중 감정감수자 자동 감수(auto_review)는 대표 결정(11/25)대로 그대로 둔다(끔)
update public.app_settings
   set value = value || jsonb_build_object('max_auto_retries', 2, 'auto_video_review', true, 'photo_check', true)
 where key = 'generation';

-- ② 모든 화의 기본 = 쇼트 방식(EP02식). 컷 방식으로 만들 화만 cut_episodes에(지금은 없음)
insert into public.app_settings (key, value) values ('shot_mode', '{"default": true, "cut_episodes": []}'::jsonb)
on conflict (key) do update set value = public.app_settings.value || jsonb_build_object('default', true, 'cut_episodes', coalesce(public.app_settings.value->'cut_episodes', '[]'::jsonb));
