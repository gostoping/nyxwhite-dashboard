-- 12/7: 쇼트 방식(multishot) 생성의 예상 비용이 사진→영상(i2v) 단가로 저장돼 실제(참고이미지 ref 단가)의 57%뿐이었다.
-- 아직 만들지 않은 쇼트 방식 생성의 예상 비용을 실제 결제 단가(ref)로 다시 계산한다(만든 것·기록은 그대로).
update public.production_cuts c
   set est_usd = round((c.seconds * p.usd)::numeric, 4)
  from public.price_book p
 where p.provider = 'higgsfield'
   and p.model = 'seedance-2.5-ref-' || coalesce(nullif(c.resolution, ''), '480p')
   and p.unit = 'per_second'
   and c.staging->>'method' = 'multishot'
   and c.best_take_id is null
   and c.status <> 'cancelled'
   and c.seconds is not null;
