# Değişiklikler

## v12.1.7 RC1 FIX3
- Discord.py 2.7.1 içindeki `Guild.edit(safety_alerts_channel=None)` serileştirme hatası düzeltildi; boş bırakılabilen sunucu kanal ID alanları kütüphanenin HTTP istemcisi üzerinden güncellenip yeniden okunarak doğrulanır.
- Kaynak sunucunun güvenlik uyarıları kanalı geri yüklenirken de aynı güvenli yöntem kullanılır; `None.id` hatası oluşmaz.
- Kanal referansı güncellemesi doğrulanamazsa güvenli temizlik koruması sayesinde hiçbir kanal veya rol silinmez.
- Widget kanalı kendi ayrı API uç noktası üzerinden güncellenir. Diğer rol, kanal, izin, üye-rolü, görsel, AutoMod ve rate-limit mantığı değiştirilmedi.

## v12.1.7 RC1 FIX2
- Temiz geri yükleme başlamadan önce silinecek kanallara bağlı hedef sunucu referansları (AFK, sistem, Community Kurallar/Duyurular, güvenlik uyarıları ve widget kanalı) kaldırılır; kaynak sunucunun referansları daha sonra yedekten yeniden uygulanır.
- Bu işlem, Community Kuralları/Duyuruları olarak atanmış kanalların Discord tarafından silinmesinin engellenmesi sorununu giderir. Log kanalı Community Duyuruları veya güvenlik uyarıları olarak atanmışsa da kapsar.
- Discord kanal referanslarını temizlemeyi reddederse hiçbir kanal veya rol silinmeden işlem durur. Kanal/rol silme hataları artık ID ve HTTP/Discord hata ayrıntılarıyla anında gösterilir.
- Mevcut rol, kanal, izin overwrite, üye-rolü, görsel, AutoMod geri yükleme ve rate-limit mantığı korunur.

## v12.1.6 RC1
- discord.py 2.7.1 ile uyumlu kanal sıralaması düzeltildi: GuildChannel.move() metodunun kullandığı toplu kanal sıralama HTTP uç noktası, mevcut kategori bazlı pozisyon planını tek ve yalnızca position alanlarını içeren istekle uygular.
- Sıralama isteği ayrı hata yalıtımıyla çalışır; hata üye rolleri, sunucu kimliği/görselleri, AutoMod veya sonraki aşamaları durdurmaz.
- Sıralama isteği yalnızca kanal ID'leri ve pozisyonları içerir; kanal izin overwrite'ları yeniden yazılmaz. Rol, kanal, kategori, üye rolü ve AutoMod izin mantığı değiştirilmedi.


## v12.1.4 RC1
- discord.py 2.7.1'deki erken rate-limit hatası düzeltildi: rol oluşturma kovasında hâlâ istek hakkı varken (ör. Remaining=249), uzun Reset-After penceresi sonraki isteği gönderilmeden engellemeyecek.
- Kova gerçekten tükendiğinde (`remaining <= 0`) 60 saniyelik güvenlik sınırı ve mevcut checkpoint/devam akışı korunuyor.
- Bu düzeltme Discord limitlerini aşmaz; rol silme/yeniden oluşturma, izinler, rol sıralaması, kanallar, görseller ve sunucu ayarlarını değiştirmez.


## v12.1.3 RC1
- V12.1.2 sürümünden yarım kalan rol geri yüklemeleri için debug logundan rate-limit penceresi okunur; hedefte kanal yoksa mevcut oluşturulmuş roller kaynakla eşleştirilerek devam seçeneği sunulur.
- Rol POST yanıtı `Remaining=0` olduğunda başarılı rol kaydı checkpoint dosyasına yazılır ve sonraki isteğe geçmeden işlem güvenli biçimde durur.
- Discord rol oluşturma endpoint'inin `Remaining=0` durumunu her POST yanıtından sonra kaydeder; kabul edilmiş rol eşleştirmesini disk üzerine yazar.
- Uzun per-route rate-limit beklemelerinde discord.py'nin saatler/günler süren dahili uykusu yerine 60 saniyelik koruyucu üst sınır kullanılır; sonraki rol isteğine geçmeden işlem durur.
- `.restore_state/` içinde hedef/kaynak/ZIP özeti, oluşturulan rol ID eşleştirmeleri ve işlem aşaması saklanır. Aynı ZIP ve hedefle `DEVAM` seçilerek hedefi yeniden silmeden devam edilir.
- Önceki sürümde yarım kalmış, kanalları silinmiş ve kaynak rolleri kısmen oluşturulmuş hedefler güvenli eşleşme ile algılanmaya çalışılır.
- Yeni devam kayıtları ve rate-limit durum dosyaları `.gitignore` kapsamına alındı; token veya Authorization bilgisi kaydedilmez.

## v12.1.1 RC1
- Sunucudan sunucuya kopyalama ve kaynak sunucu yedekleme akışındaki `make_backup()` argüman uyuşmazlığı düzeltildi. Fonksiyon artık isteğe bağlı güncel REST sunucu ayrıntısını kabul ediyor; hedef ön yedeği gibi tek argümanlı çağrılar da çalışıyor.
- Güncel REST nesnesi, ikon/banner/özellik metadatası için kullanılırken kanal, rol ve üye koleksiyonları önbellekteki Guild nesnesinden okunmaya devam ediyor.

## v12.1.0 RC2
- Kaynak rol sırası Discord'un native rol karşılaştırmasıyla kaydediliyor. Hedefte kaynak rollerine alt->üst sırayla ardışık pozisyonlar veriliyor; bot/entegrasyon rolleri silme ve yeniden sıralama isteğinin dışında korunuyor.
- Rol sırası sonrası `RoleOrderReport.txt` oluşturuluyor.
- Sunucu ayarlarını güncelleyen çağrılarda kısmi Guild yanıtı özellik verisini silip görsel aktarımını yanlış engellemiyor.
- Statik/animasyonlu ikon, banner, davet splash ve keşif splash birbirinden bağımsız uygulanıyor. Desteklenmeyen GIF'ler PNG ilk kareye dönüştürülüyor.
- Türkçe ve İngilizce ayrı paketler oluşturuldu.

## v12.0.0 RC1
- Temiz geri yükleme, rol silme/yeniden oluşturma, izinler, kanal yapısı ve rate-limit tanılama akışı.
## 12.1.2-rc1
- Hedef sunucunun ENHANCED_ROLE_COLORS ve ROLE_ICONS özellikleri kontrol edilerek desteklenmeyen rol süslemeleri ilk POST isteğinden önce atlanır.
- 403/429/5xx hatalarında körlemesine rol oluşturma tekrarı yapılmaz; gereksiz POST istekleri azaltılır.


## 12.1.5 RC1
- Kaynak sunucu adı, açıklaması, özellikleri, simgesi, banner'ı ve splash görselleri için taze REST bilgisine ek olarak Gateway önbelleği yedeği eklendi.
- Eksik kaynak görseli, hedef özellik kısıtı ve Discord yükleme hatasını ayıran `ServerIdentityReport.txt` eklendi.
- Geri yükleme, rol, kanal, izin, devam kaydı ve rate-limit çekirdek akışları değiştirilmedi.

## 12.1.7-rc1
- Geri yükleme sırasında hedef sunucunun MFA enum değeri mevcut `enum_value()` yardımcısıyla sayısallaştırıldı; sunucu kimliği/ayarları uygulandıktan sonra oluşan TypeError düzeltildi.
- Botun kaynak sunucuda göremediği kanal/kategoriler ve Server Members Intent sınırlamaları için erişim uyarıları eklendi.
- Herkese açık sunucuların erişim sınırları açıklandı; bot kaynak sunucuda değilse kullanıcıya yetkili erişim seçenekleri gösteriliyor.
- Hedef temizliği öncesi kanal bazında Kanalları Yönet izni kontrolü eklendi; kritik eksikte hiçbir hedef öğesi silinmiyor.
- Mevcut yedekleme/geri yükleme, rol eşleme, kanal izinleri, AutoMod ve devam kaydı akışları değiştirilmedi.
