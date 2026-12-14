# 2026-12-14 の確認記録

基準日: 2026年12月14日（日本時間）。公式に明記された予定・公開名簿・最終順位だけを収録した。

## 公式サイトと公開差分

- JBVの2026年ニュース・公認大会・年間予定、JVAの国内・国際大会予定を直接確認した。ニュース・公認大会の候補146件を再取得した。公開データは1381選手・126大会・2602エントリー・公式順位2526件。前回から選手2人・エントリー37組が増え、大会の増減と順位変更はない。
- [川崎チャレンジャー第6戦](https://www.jbv.jp/news/entry-2544.html)から辿れる[JBV公式エントリー状況](https://www.jbv.jp/register/etc/ichiran.php)を男女別に確認した。公開されている男子17組・女子20組の名前を追加した。氏名のないアンダーエイジ枠、同一ペアの重複登録、異なるペアに載った選手を含む女子3組は出場予定に入れていない。エントリー状況は開催前に変わり得るため、次回更新でも公式表示を再取得する。
- 12月12日の[YBVF series 7](https://ybvf.volleyball.ne.jp/tournament/2026%E5%B9%B4%E5%BA%A6ybvf-series-7-%E3%83%95%E3%82%B8%E3%82%AD%E3%83%8F%E3%82%A6%E3%82%B9-veluna%E3%82%AB%E3%83%83%E3%83%97-%E5%85%AC%E8%AA%8D%E3%83%93%E3%83%BC%E3%83%81%E3%83%90%E3%83%AC%E3%83%BC/)は開催案内のみで、選手別の名簿・最終順位は確認できなかった。選手や順位を補っていない。

## 未確認順位の再点検

- [U20チャンピオンシップ川崎大会](https://www.jbv.jp/news/entry-2519.html)の[最終順位PDF](https://www.jbv.jp/news/2025/BVT3_championship_result_20261122.pdf)と[女子シード表](https://www.jbv.jp/news/2025/BVT3_championship_women_seed_20261120.pdf)を再取得した。本文と両PDFのSHA256は前回と同じ。渡邊愛菜はシード表に載るが最終順位表では確認できず、「順位確認中」を維持した。最終確認期限は12月22日。
- [JVAのイタペマ大会](https://www.jva.or.jp/beach_international/2026/bpt2026/itapema/)には柴麻美／村上礼華が掲載されている。JVAから辿れる[Volleyball World現行大会ページ](https://www.volleyballworld.com/beachvolleyball/competitions/beach-elite/itapema-2026)と男女別の公式最終順位ページを確認したが、どちらも最終順位は未掲載。開催日12月9～13日を過ぎたため名簿を「順位確認中」とし、現行大会ページを関連出典に追加した。最終確認期限は2027年1月13日。
- `reports/update.json` の `resultFollowup.pending` は上記2大会。最終確認対象はまだない。相馬市長杯・新舞子大会の結果確認終了記録は維持した。

## 取得・解析と検証

- オンライン取得後の公開前検証で、既存Volleyball World処理がJVAの代替名簿へ戻る際に出典URLを失う問題を検出した。JVA出典と取得日時を保持するよう修正し、保存原本で全件を再解析して公開した。再解析時の `offline: true` は新しい取得を意味しない。
- `reports/update.json` の要確認1件は川崎チャレンジャーの女子ペア重複。取得エラー・未開催大会の消失・不明な順位の追加はない。公式プロフィール画像の差し替えは確認されなかった。
- `scripts.audit_sources` で公開大会の公式ページとPDF133件を再点検し、PDF内リンク32件・外部リンク候補252件を抽出した。PDF読み取りエラーは0件。外部リンク候補は `reports/external-candidates.json` に記録した。リンク先を見ただけで選手の出場を推測していない。
- `npm test`、`npm run test:python`、`npm run test:e2e`、`npm run build` を実行。新しい男女エントリー表の重複・大会名・性別ガードと、検索から選手・大会への導線、スマホ表示を確認した。
