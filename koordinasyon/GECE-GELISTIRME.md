# Yakup gece incelemesi

Yönetim → Sorun kayıtları bölümünde hatayı, beklenen sonucu ve varsa mesaj numarasını girin. Gece geliştirme panelinden şef ve yedek şef seçilebilir. İşçi gemini-4-hydrogen-high kullanır. Şef Neon Medium'a erişemezse yedek modele geçer. Aynı model iki rolü üstlendiğinde her çağrı ayrı bir CLI oturumudur.

## Kalıcı kayıtlar

Sohbet silindiğinde normal kullanıcı ekranından kaldırılır. İnceleme kayıtları, mesajlar, dosya bağlantıları ve hata bildirimleri ayrı review_ tablolarında kalır. Sistem kurulmadan önce silinen içerikler geri alınmaz. İşlem adımları task_runs ile task_steps tablolarından alınır. Kaydedilmemiş akış parçaları ve uygulama dışında yapılan işlemler kapsam dışıdır.

Yakup'ta X:\Istanbulzemin\index\nightly\files içerik özetine göre saklanan kopyaları içerir. İndeksli kaynaklar belge kimliği üzerinden, yüklemeler ve çıktılar uygulamanın ilgili dizinlerinden kopyalanır. Eksik veya değiştirilmiş dosyaların durumu kayda girer. Her kaynak dosyanın özgün sürümünün bulunması garanti edilmez. Sohbetler ve dosyalar Google CLI incelemesine açılır. Belgelerdeki talimatlara güvenilmemesi yönünde modele talimat verilir. Bu bir işletim sistemi güvenlik sınırı değildir.

## İş sırası

Istanbulzemin-Nightly görevini izadmin çalıştırır. Her 15 dakikada kontrol edilir. Varsayılan çalışma aralığı İstanbul saatiyle 01.00–07.00 arasıdır. Önceki gün sonuna kadar işlenmemiş tüm kayıtlar alınır. İlk çalışmada mevcut geçmiş de dahil edilir. Önce manuel kayıtlar ve sohbetler sınıflanır. Sorun listesi tamamlandıktan sonra her madde sırayla teşhis, plan, uygulama, test ve incelemeden geçer.

Kod fix/iyilestirme-plani dalından alınır. Her grup için Git sürümü sabitlenir. Proje dosyaları ayrı kopyalara çıkarılır. Veritabanları ve depo kökündeki anahtarlar çalışma kopyasına eklenmez. Her iş kendi yamasını üretir. Şef onayı, yeni testin eski sürümde başarısız olması, adayda geçmesi ve temel testlerin başarılı olması gereklidir. Yama otomatik yayımlanmaz. Reddedilen iş ikinci denemenin ardından sonraki zamanlayıcı kontrolünde sürdürülür. Bekleyen ilk madde onaylanana kadar sonraki maddeler bekler. Uzun işlemler sonrasında bir sonraki kontrol kaldığı yerden devam eder. Modu kapatmak başlamış model çağrısını sonlandırmaz.

## Bakım

- X:\Istanbulzemin\development\runner görev kodunu içerir. Web uygulamasının canlı güncelleyicisi bu kopyayı güncellemez.
- X:\Istanbulzemin\development\upstream.git GitHub önbelleğidir. batches altında inventory.json, kanıtlar, her maddenin planı, işçi raporu, testler, inceleme ve candidate.patch bulunur. state.json sırayı korur.
- X:\Istanbulzemin\index\nightly altında settings.json, worker.json ve latest.json tutulur. İşçi ve inceleme kopyaları için otomatik silme etkin değildir. Disk kullanımı ve erişim yetkileri izlenmelidir.
- scripts/nightly_improvement.py ilk sentetik pilot içindir. Güncel zamanlayıcı scripts/review_team.py kullanır. İki görevi aynı anda aynı kayıtlar üzerinde çalıştırmayın.
