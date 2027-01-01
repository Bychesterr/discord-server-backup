# Discord Sunucu Yedekleme ve Geri Yükleme — v12.1.7 RC1 FIX3

**İngilizce / Türkçe kaynak kodu erişilebilir proje.** Bu sürüm ayrı EN ve TR dağıtımları sunar. Resmî Discord bot hesabıyla desteklenen sunucu yapısını ZIP olarak yedekler ve başka bir sunucuya geri yükler.

> **Lisans:** İzin verilen ticari olmayan kullanımlar için PolyForm Noncommercial License 1.0.0 geçerlidir. Genel olarak ticari kullanım için ayrıca yazılı ticari lisans gerekir. [`LICENSE`](LICENSE) ve [`COMMERCIAL-LICENSING-TR.md`](COMMERCIAL-LICENSING-TR.md) dosyalarını okuyun. Bu proje kaynak kodu erişilebilir bir yazılımdır; OSI onaylı açık kaynak yazılım değildir.

## Dil seçimi

- `EN/` — İngilizce uygulama, talimatlar ve `translations_en.json`.
- `TR/` — Türkçe uygulama ve talimatlar.

FIX3 sürümünde program içinde dil seçme menüsü yoktur. İstediğiniz dile ait klasörü/ZIP paketini kullanın.

## Özellikler

- ZIP yedekleme, temiz geri yükleme ve sunucudan sunucuya kopyalama.
- Rolleri yeniden oluşturma, izinler ve göreli rol hiyerarşisi.
- Kategori/kanal yapısı ve izin overwrite kayıtları.
- Discord özelliklerine bağlı sunucu kimliği ve görsel aktarımı.
- Desteklenen AutoMod ve Community/güvenlik ayarları.
- Hedef sunucuda zaten bulunan üyeler için üye-rol atamaları.
- Bot envanteri ve yerel OAuth2 bot kurulum HTML sayfası.
- Geri yükleme tanılaması, rol sırası raporu ve rate-limit devam kaydı.

## Güvenlik ve sınırlamalar

Temiz geri yükleme, hedefte botun yönetebildiği kanal/kategorileri ve normal rolleri siler. Silinen kanallardaki eski mesajlar yedeklenmez ve kaybolur. Temizlikten önce hedef sunucunun desteklenen yapısı için mümkün olan bir ZIP yedeği alınır. `@everyone`, botun kendi rolleri ve Discord/entegrasyon tarafından yönetilen roller korunur. Discord izinleri, rol hiyerarşisi, sunucu özellikleri ve API sınırları geçerlidir. Kullanıcı hesabı tokeni kullanmayın.

Önce geçici/test sunucusunda deneyin. Bakımcı İngilizce FIX3 kopyalama akışını 1 Ocak 2027 tarihinde canlı Discord üzerinde test etti. Türkçe paket kaynak eşdeğerliği ve statik paket kontrollerinden geçti; ayrıca canlı Discord testi burada belgelenmemiştir. Bu sonuç her sunucu yapılandırması için garanti değildir.

## Kurulum

`TR/discord_backup_tool/KURULUM.txt` veya `EN/discord_backup_tool/INSTALL.txt` dosyasına bakın. Python 3.10+ gerekir; her paketin `requirements.txt` dosyasındaki bağımlılıkları kurun. Discord Developer Portal'da Server Members Intent'i açın. Yalnızca bot tokeni kullanın.

## Lisanslama

- İzin verilen ticari olmayan kullanım, değiştirme ve yeniden dağıtım `LICENSE` dosyasındaki PolyForm Noncommercial License 1.0.0 metnine tabidir.
- Bu lisansın kendisi tarafından zaten izin verilmeyen ticari kullanımlar başlamadan önce ayrı yazılı ticari lisans gerektirir.
- Planlanan ticari model, görüşülerek belirlenecek gelir payıdır. **Varsayılan bir yüzde belirlenmemiştir.** Oran, gelir matrahı, raporlama, denetim, ödeme ve kapsam iki tarafça imzalanan sözleşmede yazılmalıdır.
- PolyForm Noncommercial lisansı bazı hayır kurumları, eğitim kurumları, kamu araştırma, kamu güvenliği/sağlık, çevre koruma ve devlet kurumları için özel izin hükümleri içerir. README bu lisans metnini değiştirmez; tam metni okuyun.

`TICARI-LISANS-SOZLESME-TASLAGI.md` yalnızca müzakere taslağıdır, imzalanmış sözleşme değildir. Ticari lisans başvuruları ve özel güvenlik bildirimleri için: **thebychesterr@gmail.com**.

## Katkılar

Katkıda bulunan kişi için Contributor License Agreement (CLA) hazırlanıp kabul edilene kadar kod katkılarını birleştirmeyin. Bakımcı ayrı ticari lisanslar vermeyi planladığından, katkı kodunun ticari çift lisanslamaya uygun haklarla sunulacağı açıkça kararlaştırılmalıdır. Sorun bildirimleri ve özellik önerileri açıktır. Token, özel sunucu ID'si, yedek ZIP'i veya tanılama kaydı paylaşmayın.

## Üçüncü taraf paketler

`THIRD-PARTY-NOTICES.md` dosyasına bakın. Bağımlılıklar kendi lisanslarına tabidir; bu projenin lisansı üçüncü taraf lisanslarını değiştirmez.
