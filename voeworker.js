// Cloudflare Worker: Live VOE.sx Video Gallery + Ad-Free Native HLS Extractor & Proxy
// Deploy directly to Cloudflare Workers (wrangler deploy or paste in Dashboard -> Quick Edit)

const VOE_API_KEY = "K5npPDVzWDk6TVmDXmPnnCuOPVYvFBjA05dqDrBzUW3cnVhOFyvXi28aqer7sM3h";
const VOE_LIST_API = "https://voe.sx/api/file/list";
const UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
  "Access-Control-Allow-Headers": "Range, Content-Type",
};

// Original HD studio poster thumbnails & metadata (Brazzers + NaughtyAmerica Nov-Dec 2026)
const STUDIO_META = {"sold the best of slutty realtors":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"23 dec 2026","models":["Rachel Starr","Van Wylde","Siri Dahl","Keiran Lee","Stephanie West","Layla Sin"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/e14/ae7/e04/b10/440/981/2e9/bec/c3e/2d6/fe/poster/poster_01.jpg"},"let s be frank and fuck":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"22 dec 2026","models":["Keiran Lee","Violet Myers"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/ef8/228/ca3/14e/4a1/881/419/e6b/b09/8f5/ec/poster/poster_01.jpg"},"yoga class crashers":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"21 dec 2026","models":["Kyle Mason","Derek Savage","Charli Rose"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/67f/b41/231/b68/45c/7b8/29f/d3e/3d8/d64/e9/poster/poster_01.jpg"},"creampie slut meets her match":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"21 dec 2026","models":["Zac Wild","Aubree Valentine"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/956/e46/b35/f82/41e/296/dc0/58a/6c6/90b/33/poster/poster_01.jpg"},"up and cumming":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"20 dec 2026","models":["Keiran Lee","Kim Cashian"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/f1c/a90/fb4/b46/4ce/da4/19b/ec0/144/120/88/poster/poster_01.jpg"},"vacation sex is best":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"19 dec 2026","models":["Grego the POV Man","Abby Love"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/a4f/ac6/cf2/e99/462/582/e14/6a2/a50/bc1/3b/poster/poster_01.jpg"},"the brazzers gameshow s1 ep 4":{"studio":"Brazzers","subsite":"ZZ Series","date":"18 dec 2026","models":["JMac","Anissa Kate","Scott Nails","Blake Blossom","Victor Ray","Sly Diggler"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/273/316/992/25a/4be/0ba/5ac/452/c69/661/96/poster/poster_01.jpg"},"best of zz isiah maxwell":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"18 dec 2026","models":["Adriana Chechik","Misty Stone","Ashley Adams","Tia Cyrus","Lisa Ann","Isiah Maxwell"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/be1/43a/af9/263/4d2/083/a3c/8bd/4c0/bec/6e/poster/poster_01.jpg"},"caught at the block party":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"17 dec 2026","models":["Filou Fitt","Annistar","Tokyo Drift"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/d3a/26e/848/3be/4bf/0af/feb/7ec/2ab/6a0/bb/poster/poster_01.jpg"},"french with benefits":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"16 dec 2026","models":["Danny D","Jade Jadore"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/bba/c2d/1b9/ae6/45b/0a0/3ff/51f/cbf/dfa/52/poster/poster_01.jpg"},"get in loser we re going to pound town":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"15 dec 2026","models":["Van Wylde","Carmen Caliente","Abigaiil Morris"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/36d/d54/f92/702/492/eba/90d/9d0/cc9/917/22/poster/poster_01.jpg"},"hot and creamy the best of brazzers baristas":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"14 dec 2026","models":["Karma Rx","Justin Hunt","Xander Corvus","Chris Diamond","Isis Love","Barbie Sins"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/087/0ea/fa0/1d9/4e3/5a7/aab/433/c49/7ae/41/poster/poster_01.jpg"},"the booty bribe":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"14 dec 2026","models":["Anissa Miller","Massimo"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/34c/4dc/010/4e7/462/baf/c22/39b/d5a/b31/a4/poster/poster_01.jpg"},"brazzers uk behind the scenes":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"13 dec 2026","models":["Danny D","Maddie Wren","Brady Bud"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/950/e5d/84f/59d/407/bb2/b3f/2ae/b59/345/25/poster/poster_01.jpg"},"ready for booty":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"12 dec 2026","models":["Mick Blue","Willow Ryder"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/5b4/90f/42b/222/4df/c84/df6/cc9/f2e/d48/0c/poster/poster_01.jpg"},"the brazzers gameshow s1 ep 3":{"studio":"Brazzers","subsite":"ZZ Series","date":"11 dec 2026","models":["JMac","Isiah Maxwell","Ricky Johnson","Small Hands","Kendra Sunderland","Blake Blossom"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/18e/d34/c63/1e0/4f5/39f/ec9/d94/a2c/02b/c0/poster/poster_01.jpg"},"thieving parking garage pussy":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"11 dec 2026","models":["Jordi El Nino Polla","SoyAndreaRamz"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/9dd/fd5/6b0/cd3/41c/fa1/16e/e7e/58f/a58/90/poster/poster_01.jpg"},"fucked by an angel":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"10 dec 2026","models":["Keiran Lee","Black Angel"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/31f/214/6ac/ef3/43d/9b4/509/3ee/838/c30/96/poster/poster_01.jpg"},"beautiful booties the best of ass worship":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"9 dec 2026","models":["Adriana Chechik","Sean Lawless","Xander Corvus","Kelsi Monroe","Cali Carter","Megan Rain"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/ddf/bb3/f8b/17a/4c0/a9d/8c6/5de/090/934/41/poster/poster_01.jpg"},"yoga fuck with a view":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"8 dec 2026","models":["Grego the POV Man","Lymor"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/a84/800/6d7/f95/421/d89/100/704/824/91e/d2/poster/poster_01.jpg"},"cougar at her old hunting ground":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"7 dec 2026","models":["Diego Perez","Danielle Renae","Peter Fox"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/f71/5ab/370/0c4/4d8/d82/b26/235/751/020/6b/poster/poster_01.jpg"},"elly flies to pound town":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"7 dec 2026","models":["Keiran Lee","Elly Clutch"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/1f6/6df/415/3a8/4c0/9af/736/b7d/594/45d/65/poster/poster_01.jpg"},"clubs holes":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"6 dec 2026","models":["Ryan Reid","Victor Ray","Destiny Mira","Ethan Seeks"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/f24/23c/bb8/544/448/fab/36f/8e6/f52/82a/de/poster/poster_01.jpg"},"we share everything":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"5 dec 2026","models":["Blake Blossom","Roxie Sinner","Girthmasterr"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/85a/e73/01c/576/413/6b0/283/5ba/d59/08e/dd/poster/poster_01.jpg"},"come one come all the best of gangbangs":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"4 dec 2026","models":["Karma Rx","Mick Blue","Bridgette B","Michael Vegas","Jordi El Nino Polla","Gina Valentina"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/022/502/3b6/ae0/47e/38f/663/89f/396/be4/dd/poster/poster_01.jpg"},"the brazzers gameshow s1 ep 2":{"studio":"Brazzers","subsite":"ZZ Series","date":"4 dec 2026","models":["Mick Blue","Cherie Deville","Richelle Ryan","Isiah Maxwell","Blake Blossom","Jimmy Bud"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/225/8df/886/c0b/43a/485/40d/47f/8f2/196/b3/poster/poster_01.jpg"},"game day is milf day":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"3 dec 2026","models":["Mighty Dee","Raissa Bellini"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/1c9/4f0/270/495/4b3/39c/44f/837/7f0/861/79/poster/poster_01.jpg"},"plugging the party slut":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"2 dec 2026","models":["Danny D","Sam Bourne","Iris Leon"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/231/27f/7fd/a1c/4f7/4a3/715/d61/e94/157/7e/poster/poster_01.jpg"},"the it girl effect":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"1 dec 2026","models":["Kali Roses","Scott Nails"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/760/3c3/350/313/40b/ea2/243/801/0db/1da/e5/poster/poster_01.jpg"},"clean my pool and pound my pussy":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"30 nov 2026","models":["Jordi El Nino Polla","Miss Lexa"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/687/add/750/936/4d9/3b1/e3f/ab2/770/a91/00/poster/poster_01.jpg"},"best of zz olivia austin":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"30 nov 2026","models":["JMac","Olivia Austin","Xander Corvus","Charles Dera","Keiran Lee","Ricky Johnson"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/99c/e06/7dc/e07/4df/d98/66a/f4f/984/3af/6e/poster/poster_01.jpg"},"indoor pool pussy":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"29 nov 2026","models":["Ryan Reid","Victor Ray","Cubbi Thompson"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/d8e/e5f/d24/3e0/4ac/3ae/89d/fc2/2b7/91a/83/poster/poster_01.jpg"},"double trouble more of the best of lookalikes":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"27 nov 2026","models":["Van Wylde","Xander Corvus","Ella Knox","Keiran Lee","Sybil Stallone","Izzy Lush"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/449/433/5db/e9e/46d/6a3/8c1/335/3b2/546/48/poster/poster_01.jpg"},"the brazzers gameshow s1 ep 1":{"studio":"Brazzers","subsite":"ZZ Series","date":"27 nov 2026","models":["Dorian Del Isla","Blake Blossom","Nicole Kitt","Dwayne Foxxx","Abigaiil Morris","Victor Ray"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/477/f79/8fb/eba/4d2/b88/04a/fc1/008/8e0/60/poster/poster_01.jpg"},"chasing cyclist pussy":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"26 nov 2026","models":["Abigaiil Morris","Teddy Tarantino"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/46d/a42/514/6be/45a/4a8/e8b/0b3/463/182/6f/poster/poster_01.jpg"},"grounded double pounded":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"25 nov 2026","models":["Mick Blue","Hazel Moore","Ace Hardz"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/965/3f8/755/3fd/4c2/b84/a54/348/628/c0e/7f/poster/poster_01.jpg"},"why box suck cocks":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"25 nov 2026","models":["Ace Hardz","Richh Des"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/ae4/1e4/01d/e24/4c2/5aa/9fd/6f2/c59/145/25/poster/poster_01.jpg"},"a slob a lubed knob and pegging":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"24 nov 2026","models":["Michael Vegas","Penny Barber"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/60d/edc/4e2/75f/441/190/3f2/a4c/a76/f9b/8a/poster/poster_01.jpg"},"dilf relives the college rager":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"24 nov 2026","models":["Mick Blue","Meagan Moore"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/6bb/100/c4b/33b/41b/387/7b0/5c7/c55/015/c3/poster/poster_01.jpg"},"were you fucking this whole time":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"23 nov 2026","models":["Melztube","Peter Fox"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/602/932/6bc/096/4e8/5ac/069/801/537/dfc/05/poster/poster_01.jpg"},"check out her jugs":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"23 nov 2026","models":["Mick Blue","Riley Reign"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/8ee/7e5/ba8/ddf/4fc/58f/8da/dea/1bf/43a/ea/poster/poster_01.jpg"},"poolside romp":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"22 nov 2026","models":["Jordi El Nino Polla","Octokuro"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/42d/bd7/1b8/3a1/4db/a8d/178/1e6/383/1fa/38/poster/poster_01.jpg"},"promotional pussy":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"21 nov 2026","models":["Will Pounder","Ryan Reid"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/e57/cef/158/9b7/454/98b/58b/991/e28/5e8/a2/poster/poster_01.jpg"},"full intensity the best of rough sex":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"20 nov 2026","models":["Adriana Chechik","Mick Blue","Peta Jensen","Manuel Ferrara","Johnny Sins","Xander Corvus"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/2a0/ef3/d33/fa0/495/b8f/0e2/856/acd/8d1/38/poster/poster_01.jpg"},"not here for his wife":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"20 nov 2026","models":["Mick Blue","Erotic Medusa"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/f11/5b6/816/2ae/4ef/48c/233/359/a2b/7cf/1d/poster/poster_01.jpg"},"i ve got the npc nice phuckin cock":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"19 nov 2026","models":["Ricky Johnson","Chantal Danielle"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/3e9/dd6/74c/c9a/4ae/7bf/c67/95a/0f2/49c/f1/poster/poster_01.jpg"},"hentai house raid for cumloads":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"18 nov 2026","models":["Kyle Mason","Asteria Jade"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/02e/403/82c/0ba/47d/487/9d3/784/996/fc8/7f/poster/poster_01.jpg"},"corrupting abstinence":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"17 nov 2026","models":["Derek Savage","Nomi Carter"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/626/2e6/c79/e7f/4dc/98a/f3c/e97/e3b/bfd/4b/poster/poster_01.jpg"},"gilfs gone wild":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"16 nov 2026","models":["Sally D'Angelo","Chocolate God","Summer Angel"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/302/44e/60c/832/438/fb6/2cb/16e/acc/6f0/f4/poster/poster_01.jpg"},"keep on suckin":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"16 nov 2026","models":["Ace Hardz","Cyber Doll"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/1fc/748/439/5e8/4ea/9ac/071/f54/a46/e68/71/poster/poster_01.jpg"},"double dtf":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"15 nov 2026","models":["Mick Blue","Angela White","Zac Wild"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/e35/ba4/e66/568/402/d8d/af3/67f/ebd/38c/d6/poster/poster_01.jpg"},"a helpful wife her sex doll":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"14 nov 2026","models":["Mick Blue","Scott Nails","Lacey Jayne","Asteria Jade"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/ad4/294/6bd/893/45b/ba3/6d8/c00/5fb/f8c/65/poster/poster_01.jpg"},"inhale exhale and fuck the best of yoga babes":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"13 nov 2026","models":["Mick Blue","Michael Vegas","Van Wylde","Xander Corvus","Charles Dera","Abella Danger"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/660/c42/540/38a/4cc/397/6cf/23d/374/6ee/fb/poster/poster_01.jpg"},"sloppy sex with the stewardess the side piece":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"13 nov 2026","models":["Ace Hardz","Beca Barbie","Zoey Uso"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/718/8de/42c/fbf/43a/dbd/141/059/96d/f47/a3/poster/poster_01.jpg"},"two brats beg for her strap":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"12 nov 2026","models":["Codi Vore","Chantal Danielle","Skyla Sun"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/169/eeb/3d0/8ac/437/cb2/5cb/8d5/727/ee3/8b/poster/poster_01.jpg"},"flexibly yours":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"11 nov 2026","models":["JMac","Elly Clutch"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/99e/25e/5d0/544/444/2bd/2d2/0da/a26/28f/31/poster/poster_01.jpg"},"raige hits the stage":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"10 nov 2026","models":["Ricky Johnson","Delilah Raige"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/80b/ab1/573/0d8/43c/1bf/c38/bfd/61c/90f/de/poster/poster_01.jpg"},"best of zz kissa sins":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"9 nov 2026","models":["Johnny Sins","Luna Star","Madison Ivy","Keiran Lee","Isiah Maxwell","Scott Nails"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/f80/a1e/307/2bb/410/4ae/1d1/755/a5b/500/82/poster/poster_01.jpg"},"stare harder i want a public gym fuck":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"9 nov 2026","models":["Francis X","Sandra Mehio"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/8b8/394/442/ed6/4f4/38b/59f/c3b/d04/d97/2c/poster/poster_01.jpg"},"oily massage in my sister s guest room":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"8 nov 2026","models":["Kira Noir","Teddy Tarantino"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/d95/6e8/a20/6bf/4c2/abb/ae5/667/c26/179/ba/poster/poster_01.jpg"},"full blown":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"7 nov 2026","models":["Kyle Mason","Eddie Jaye","Arabelle Raphael","Victor Ray"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/4af/b2c/71d/6d1/42e/ea7/15b/508/985/ba5/b6/poster/poster_01.jpg"},"caught snooping":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"6 nov 2026","models":["Jordi El Nino Polla","Pom"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/e42/c61/109/53f/403/b99/01e/cf1/316/63d/0a/poster/poster_01.jpg"},"realtor reels them in":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"6 nov 2026","models":["Van Wylde","Jenna Madison"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/d28/eef/aa9/04e/4f8/f80/eae/0eb/c0f/7f5/d8/poster/poster_01.jpg"},"clean yourself up":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"5 nov 2026","models":["Paris White","Emma Rosie","Raissa Bellini"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/e7f/b43/c44/2cb/43d/883/ab1/010/2f4/724/1e/poster/poster_01.jpg"},"hello dolly the best of all dolled up":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"4 nov 2026","models":["Olivia Austin","Preston Parker","Xander Corvus","Luna Star","Kyle Mason","Victoria June"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/9b1/eb3/8dc/3e5/46e/1a5/d5c/af3/525/968/b5/poster/poster_01.jpg"},"messy massage amazing anal":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"3 nov 2026","models":["Anissa Kate","Jimmy Bud","Koda Monroe"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/102/817/b1a/ef5/4ca/aa3/ff1/041/f68/a29/b1/poster/poster_01.jpg"},"the jealous girlfriend":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"2 nov 2026","models":["Danny D","Lottie Lou"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/1f9/4ef/0bb/1e8/42f/993/622/5a8/678/cf9/df/poster/poster_01.jpg"},"she cums for the buzz":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"2 nov 2026","models":["JMac","CC Wilde"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/f22/b2f/a81/3d7/4db/784/a83/3e3/dd1/fbc/25/poster/poster_01.jpg"},"double dare cumwalk":{"studio":"Brazzers","subsite":"Brazzers Exxtra","date":"1 nov 2026","models":["Papi Rodriguez","Jessica Sodi","Scu"],"thumb":"https://media-public-ht.project1content.com/m=eaFaWHbWx/c2f/c8a/45c/37b/40a/386/b79/aa7/132/d8c/0d/poster/poster_01.jpg"},"zarina noir max fills in my sister s hot friend":{"studio":"NaughtyAmerica","subsite":"My Sister's Hot Friend","date":"23 dec 2026","models":["Zarina Noir","Max Fills"],"thumb":"https://images5.naughtycdn.com/cms/nacmscontent/v1/scenes/mshf/zarinamax/scene/sfw_horizontal/760x507c.webp"},"aiden ashley daisy stone spencer bradley sam shock in office":{"studio":"NaughtyAmerica","subsite":"Office","date":"23 dec 2026","models":["Aiden Ashley","Daisy Stone","Spencer Bradley","Sam Shock"],"thumb":"https://images1.naughtycdn.com/cms/nacmscontent/v1/scenes/toff/aidendaisyspencersamrem/scene/sfw_horizontal/760x507c.webp"},"emma rosie jason sarcinelli in my daughter s hot friend":{"studio":"NaughtyAmerica","subsite":"My Daughter's Hot Friend","date":"22 dec 2026","models":["Emma Rosie","Jason Sarcinelli"],"thumb":"https://images4.naughtycdn.com/cms/nacmscontent/v1/scenes/mdhf/emmajason/scene/sfw_horizontal/760x507c.webp"},"remy rune kyle mason in my friend s hot girl":{"studio":"NaughtyAmerica","subsite":"My Friend's Hot Girl","date":"20 dec 2026","models":["Remy Rune","Kyle Mason"],"thumb":"https://images5.naughtycdn.com/cms/nacmscontent/v1/scenes/mfhg/remykyle/scene/sfw_horizontal/760x507c.webp"},"lezley zen james deen in my friend s hot mom":{"studio":"NaughtyAmerica","subsite":"My Friend's Hot Mom","date":"20 dec 2026","models":["Lezley Zen","James Deen"],"thumb":"https://images1.naughtycdn.com/cms/nacmscontent/v1/scenes/mfhm/lezleyjamesrem/scene/sfw_horizontal/760x507c.webp"},"anastasia west juan loco in my sister s hot friend":{"studio":"NaughtyAmerica","subsite":"My Sister's Hot Friend","date":"19 dec 2026","models":["Anastasia West","Juan Loco"],"thumb":"https://images2.naughtycdn.com/cms/nacmscontent/v1/scenes/mshf/anastasiajuan/scene/sfw_horizontal/760x507c.webp"},"annie king juan loco in pse porn star experience":{"studio":"NaughtyAmerica","subsite":"PSE Porn Star Experience","date":"18 dec 2026","models":["Annie King","Juan Loco"],"thumb":"https://images1.naughtycdn.com/cms/nacmscontent/v1/scenes/psex/anniejuan/scene/sfw_horizontal/760x507c.webp"},"priya anjali rai tyler nixon in my first sex teacher":{"studio":"NaughtyAmerica","subsite":"My First Sex Teacher","date":"18 dec 2026","models":["Priya Anjali Rai","Tyler Nixon"],"thumb":"https://images1.naughtycdn.com/cms/nacmscontent/v1/scenes/mfst/priyatylerrem/scene/sfw_horizontal/760x507c.webp"},"lady lorreign brock cooper in thundercock":{"studio":"NaughtyAmerica","subsite":"Thundercock","date":"17 dec 2026","models":["Lady LorReign","Brock Cooper"],"thumb":"https://images5.naughtycdn.com/cms/nacmscontent/v1/scenes/nathck/ladybrock/scene/sfw_horizontal/760x507c.webp"},"alexa chains isiah maxwell in dirty wives club":{"studio":"NaughtyAmerica","subsite":"Dirty Wives Club","date":"16 dec 2026","models":["Alexa Chains","Isiah Maxwell"],"thumb":"https://images1.naughtycdn.com/cms/nacmscontent/v1/scenes/nadwc/alexaisiah/scene/sfw_horizontal/760x507c.webp"}};
const HTML_TEMPLATE = "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"UTF-8\" />\n<meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0, viewport-fit=cover\" />\n<meta name=\"theme-color\" content=\"#090b10\" />\n<meta name=\"apple-mobile-web-app-capable\" content=\"yes\" />\n<meta name=\"apple-mobile-web-app-status-bar-style\" content=\"black-translucent\" />\n<title>VOE Stream Vault</title>\n<script src=\"https://cdn.jsdelivr.net/npm/hls.js@1/dist/hls.min.js\"></script>\n<style>\n  :root {\n    --bg: #090b10;\n    --panel: #111520;\n    --panel2: #171d2c;\n    --border: #242d42;\n    --text: #eef2fa;\n    --muted: #8b9bb8;\n    --accent: #6366f1;\n    --accent2: #ec4899;\n    --green: #10b981;\n  }\n  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }\n  html, body { overflow-x: hidden; }\n  body {\n    margin: 0;\n    background: radial-gradient(circle at top right, rgba(99,102,241,.12), transparent 35%),\n                radial-gradient(circle at top left, rgba(236,72,153,.09), transparent 30%),\n                var(--bg);\n    color: var(--text);\n    font-family: -apple-system, BlinkMacSystemFont, \"Segoe UI\", Roboto, Inter, sans-serif;\n    min-height: 100vh;\n    min-height: 100dvh;\n    padding-bottom: env(safe-area-inset-bottom, 0px);\n    touch-action: manipulation;\n  }\n  header {\n    position: sticky;\n    top: 0;\n    z-index: 30;\n    background: rgba(9, 11, 16, 0.9);\n    backdrop-filter: blur(14px);\n    -webkit-backdrop-filter: blur(14px);\n    border-bottom: 1px solid var(--border);\n    padding-top: env(safe-area-inset-top, 0px);\n  }\n  .header-inner {\n    max-width: 1360px;\n    margin: 0 auto;\n    padding: 14px 20px;\n    display: flex;\n    gap: 14px;\n    flex-wrap: wrap;\n    align-items: center;\n    justify-content: space-between;\n  }\n  .brand {\n    display: flex;\n    align-items: center;\n    gap: 10px;\n    font-size: 20px;\n    font-weight: 800;\n    letter-spacing: -0.02em;\n  }\n  .brand-dot {\n    width: 11px;\n    height: 11px;\n    border-radius: 50%;\n    background: linear-gradient(135deg, var(--accent), var(--accent2));\n    box-shadow: 0 0 12px rgba(236,72,153,.7);\n  }\n  .controls {\n    display: flex;\n    gap: 10px;\n    flex-wrap: wrap;\n    align-items: center;\n    flex: 1;\n    justify-content: flex-end;\n  }\n  .search {\n    background: var(--panel);\n    border: 1px solid var(--border);\n    color: var(--text);\n    padding: 9px 14px;\n    border-radius: 10px;\n    font-size: 14px;\n    min-width: 240px;\n    flex: 1;\n    max-width: 380px;\n    outline: none;\n  }\n  .search:focus { border-color: var(--accent); }\n  select, .btn {\n    background: var(--panel);\n    border: 1px solid var(--border);\n    color: var(--text);\n    padding: 8px 12px;\n    border-radius: 10px;\n    font-size: 13px;\n    font-weight: 600;\n    cursor: pointer;\n  }\n  .btn:hover, select:hover { border-color: #3d4d70; }\n  .btn-primary {\n    background: linear-gradient(135deg, var(--accent), #4f46e5);\n    border-color: transparent;\n    color: #fff;\n  }\n  .btn-primary:hover { filter: brightness(1.08); }\n  main {\n    max-width: 1360px;\n    margin: 0 auto;\n    padding: 20px 20px 64px;\n  }\n  .bar {\n    display: flex;\n    gap: 8px;\n    flex-wrap: wrap;\n    align-items: center;\n    justify-content: space-between;\n    margin-bottom: 18px;\n  }\n  .pills { display: flex; gap: 8px; flex-wrap: wrap; }\n  .pill {\n    padding: 6px 13px;\n    border-radius: 999px;\n    background: var(--panel);\n    border: 1px solid var(--border);\n    color: var(--muted);\n    font-size: 12px;\n    font-weight: 600;\n    cursor: pointer;\n  }\n  .pill.active {\n    background: var(--accent);\n    border-color: var(--accent);\n    color: #fff;\n  }\n  .meta-line { font-size: 12px; color: var(--muted); }\n  .grid {\n    display: grid;\n    grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));\n    gap: 18px;\n  }\n  .card {\n    background: var(--panel);\n    border: 1px solid var(--border);\n    border-radius: 14px;\n    overflow: hidden;\n    cursor: pointer;\n    transition: transform .18s ease, border-color .18s ease, box-shadow .18s ease;\n    display: flex;\n    flex-direction: column;\n  }\n  .card:hover {\n    transform: translateY(-3px);\n    border-color: #3b4b6e;\n    box-shadow: 0 12px 28px rgba(0,0,0,.45);\n  }\n  .thumb-wrap {\n    position: relative;\n    width: 100%;\n    aspect-ratio: 16 / 9;\n    background: #06070b;\n    overflow: hidden;\n  }\n  .thumb-wrap img {\n    width: 100%;\n    height: 100%;\n    object-fit: cover;\n    transition: transform .28s ease;\n    display: block;\n  }\n  .card:hover .thumb-wrap img { transform: scale(1.04); }\n  .play-overlay {\n    position: absolute;\n    inset: 0;\n    background: linear-gradient(to top, rgba(0,0,0,.65) 0%, transparent 45%);\n    display: flex;\n    align-items: center;\n    justify-content: center;\n  }\n  .play-icon {\n    width: 50px;\n    height: 50px;\n    border-radius: 50%;\n    background: rgba(99, 102, 241, 0.88);\n    display: flex;\n    align-items: center;\n    justify-content: center;\n    opacity: 0;\n    transform: scale(0.9);\n    transition: opacity .18s ease, transform .18s ease;\n    box-shadow: 0 6px 20px rgba(0,0,0,.5);\n  }\n  .card:hover .play-icon { opacity: 1; transform: scale(1); }\n  .play-icon::after {\n    content: \"\";\n    margin-left: 4px;\n    border-style: solid;\n    border-width: 9px 0 9px 16px;\n    border-color: transparent transparent transparent #fff;\n  }\n  .badge-studio {\n    position: absolute;\n    top: 10px;\n    left: 10px;\n    font-size: 11px;\n    font-weight: 700;\n    padding: 3px 8px;\n    border-radius: 6px;\n    background: rgba(9,11,16,.82);\n    border: 1px solid rgba(255,255,255,.14);\n    color: #fff;\n  }\n  .badge-studio.Brazzers { background: rgba(234, 179, 8, .9); color: #111; border: none; }\n  .badge-studio.NaughtyAmerica { background: rgba(236, 72, 153, .9); color: #fff; border: none; }\n  .badge-dur {\n    position: absolute;\n    bottom: 8px;\n    right: 8px;\n    font-size: 11px;\n    font-weight: 700;\n    padding: 2px 7px;\n    border-radius: 5px;\n    background: rgba(0,0,0,.82);\n    color: #fff;\n  }\n  .card-body { padding: 12px 14px 14px; display: flex; flex-direction: column; gap: 6px; flex: 1; }\n  .card-title {\n    font-size: 14px;\n    font-weight: 700;\n    line-height: 1.35;\n    display: -webkit-box;\n    -webkit-line-clamp: 2;\n    -webkit-box-orient: vertical;\n    overflow: hidden;\n  }\n  .card-sub { font-size: 12px; color: var(--muted); display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; }\n  .models { font-size: 11px; color: #a5b4fc; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }\n  .empty {\n    text-align: center;\n    padding: 60px 20px;\n    color: var(--muted);\n    background: var(--panel);\n    border: 1px solid var(--border);\n    border-radius: 14px;\n  }\n  .modal {\n    position: fixed;\n    inset: 0;\n    z-index: 60;\n    background: rgba(4, 6, 10, 0.9);\n    backdrop-filter: blur(8px);\n    display: none;\n    align-items: center;\n    justify-content: center;\n    padding: 20px;\n  }\n  .modal.open { display: flex; }\n  .modal-box {\n    width: 100%;\n    max-width: 1060px;\n    background: var(--panel);\n    border: 1px solid var(--border);\n    border-radius: 16px;\n    overflow: hidden;\n    box-shadow: 0 24px 64px rgba(0,0,0,.7);\n  }\n  .modal-head {\n    padding: 12px 16px;\n    display: flex;\n    align-items: center;\n    justify-content: space-between;\n    gap: 12px;\n    border-bottom: 1px solid var(--border);\n  }\n  .modal-title { font-size: 15px; font-weight: 700; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }\n  .player-stage {\n    position: relative;\n    width: 100%;\n    aspect-ratio: 16 / 9;\n    background: #000;\n  }\n  .player-video, .player-frame {\n    position: absolute;\n    inset: 0;\n    width: 100%;\n    height: 100%;\n    border: 0;\n    background: #000;\n    display: none;\n  }\n  .player-loader {\n    position: absolute;\n    inset: 0;\n    display: flex;\n    flex-direction: column;\n    align-items: center;\n    justify-content: center;\n    gap: 10px;\n    background: rgba(6, 8, 12, 0.85);\n    color: var(--text);\n    font-size: 14px;\n    z-index: 5;\n  }\n  .spinner {\n    width: 34px;\n    height: 34px;\n    border: 3px solid rgba(255,255,255,.16);\n    border-top-color: var(--accent);\n    border-radius: 50%;\n    animation: spin .8s linear infinite;\n  }\n  @keyframes spin { to { transform: rotate(360deg); } }\n  .modal-foot {\n    padding: 12px 16px;\n    display: flex;\n    flex-wrap: wrap;\n    gap: 10px;\n    align-items: center;\n    justify-content: space-between;\n    border-top: 1px solid var(--border);\n    font-size: 12px;\n    color: var(--muted);\n  }\n  .modal-actions {\n    display: flex;\n    gap: 8px;\n    flex-wrap: wrap;\n    align-items: center;\n  }\n  .status-pill {\n    display: inline-block;\n    padding: 3px 8px;\n    border-radius: 6px;\n    font-size: 11px;\n    font-weight: 700;\n    background: rgba(16,185,129,.16);\n    color: #6ee7b7;\n    margin-right: 8px;\n  }\n  /* Touch devices: keep play button subtly visible */\n  @media (hover: none) {\n    .play-icon { opacity: 0.88; transform: scale(0.92); width: 46px; height: 46px; }\n    .card:hover { transform: none; }\n    .card:active { transform: scale(0.985); }\n  }\n  /* Mobile & Phone Responsive Layout */\n  @media (max-width: 680px) {\n    .header-inner {\n      padding: 10px 12px;\n      gap: 10px;\n    }\n    .brand { font-size: 17px; }\n    .controls {\n      width: 100%;\n      flex: 1 1 100%;\n      justify-content: stretch;\n      gap: 8px;\n    }\n    .search {\n      min-width: 0;\n      max-width: none;\n      width: 100%;\n      flex: 1 1 100%;\n      font-size: 16px; /* prevents iOS Safari auto-zoom */\n      padding: 10px 12px;\n    }\n    select, .btn {\n      font-size: 14px;\n      min-height: 40px;\n      padding: 8px 11px;\n    }\n    #sortSelect { flex: 1; min-width: 0; }\n    #refreshBtn { flex-shrink: 0; }\n    main { padding: 12px 12px 48px; }\n    .bar {\n      flex-direction: column;\n      align-items: stretch;\n      gap: 8px;\n      margin-bottom: 12px;\n    }\n    .pills {\n      flex-wrap: nowrap;\n      overflow-x: auto;\n      -webkit-overflow-scrolling: touch;\n      scrollbar-width: none;\n      padding-bottom: 2px;\n    }\n    .pills::-webkit-scrollbar { display: none; }\n    .pill {\n      flex: 0 0 auto;\n      padding: 7px 14px;\n      font-size: 13px;\n    }\n    .grid {\n      grid-template-columns: 1fr;\n      gap: 14px;\n    }\n    .card { border-radius: 12px; }\n    .card-body { padding: 11px 12px 13px; }\n    .card-title { font-size: 15px; }\n    .modal {\n      padding: 0;\n      align-items: flex-start;\n      overflow-y: auto;\n    }\n    .modal-box {\n      max-width: 100%;\n      min-height: 100dvh;\n      border-radius: 0;\n      border: 0;\n      display: flex;\n      flex-direction: column;\n      padding-top: env(safe-area-inset-top, 0px);\n      padding-bottom: env(safe-area-inset-bottom, 0px);\n    }\n    .modal-head {\n      padding: 10px 12px;\n      flex-wrap: wrap;\n      gap: 8px;\n    }\n    .modal-title {\n      flex: 1 1 100%;\n      font-size: 14px;\n      white-space: normal;\n      line-height: 1.3;\n    }\n    .modal-head-btns {\n      width: 100%;\n      display: flex;\n      gap: 8px;\n    }\n    .modal-head-btns .btn, .modal-head-btns select {\n      flex: 1;\n      text-align: center;\n      min-height: 40px;\n    }\n    .modal-foot {\n      padding: 12px;\n      flex-direction: column;\n      align-items: stretch;\n      gap: 10px;\n    }\n    .modal-actions {\n      width: 100%;\n      display: grid;\n      grid-template-columns: 1fr 1fr;\n      gap: 8px;\n    }\n    .modal-actions .btn {\n      width: 100%;\n      text-align: center;\n      min-height: 42px;\n      display: inline-flex;\n      align-items: center;\n      justify-content: center;\n    }\n  }\n</style>\n</head>\n<body>\n<header>\n  <div class=\"header-inner\">\n    <div class=\"brand\"><span class=\"brand-dot\"></span>VOE Stream Vault</div>\n    <div class=\"controls\">\n      <input id=\"searchInput\" class=\"search\" type=\"search\" placeholder=\"Search title, model, studio, date...\" />\n      <select id=\"sortSelect\">\n        <option value=\"uploaded\">Newest Uploaded</option>\n        <option value=\"length\">Longest First</option>\n        <option value=\"title\">Title A-Z</option>\n      </select>\n      <button id=\"refreshBtn\" class=\"btn btn-primary\" onclick=\"refreshLive()\">↻ Refresh</button>\n    </div>\n  </div>\n</header>\n\n<main>\n  <div class=\"bar\">\n    <div class=\"pills\" id=\"studioPills\"></div>\n    <div class=\"meta-line\" id=\"statusLine\">Loaded __INITIAL_COUNT__ video(s) · Updated __FETCHED_AT__</div>\n  </div>\n  <div id=\"grid\" class=\"grid\"></div>\n</main>\n\n<div id=\"playerModal\" class=\"modal\" onclick=\"if(event.target===this)closeModal()\">\n  <div class=\"modal-box\">\n    <div class=\"modal-head\">\n      <div id=\"modalTitle\" class=\"modal-title\"></div>\n      <div class=\"modal-head-btns\" style=\"display:flex;gap:8px;align-items:center;\">\n        <select id=\"qualitySelect\" style=\"display:none;\" onchange=\"changeQuality(this.value)\"></select>\n        <button id=\"modeToggleBtn\" class=\"btn\" onclick=\"togglePlayerMode()\">Iframe</button>\n        <button class=\"btn\" onclick=\"closeModal()\">✕ Close</button>\n      </div>\n    </div>\n    <div class=\"player-stage\">\n      <div id=\"playerLoader\" class=\"player-loader\">\n        <div class=\"spinner\"></div>\n        <div id=\"loaderText\">Extracting VOE HD HLS stream...</div>\n      </div>\n      <video id=\"playerVideo\" class=\"player-video\" controls playsinline></video>\n      <iframe id=\"playerIframe\" class=\"player-frame\" allowfullscreen allow=\"autoplay; fullscreen; picture-in-picture\"></iframe>\n    </div>\n    <div class=\"modal-foot\">\n      <div><span id=\"playerModeBadge\" class=\"status-pill\">HD HLS</span><span id=\"modalMeta\"></span></div>\n      <div class=\"modal-actions\">\n        <button id=\"copyBtn\" class=\"btn\" onclick=\"copyEmbed()\">Copy Embed</button>\n        <a id=\"openVoeLink\" class=\"btn btn-primary\" href=\"#\" target=\"_blank\" style=\"text-decoration:none;\">Open on VOE ↗</a>\n      </div>\n    </div>\n  </div>\n</div>\n\n<script>\nlet VIDEOS = __INITIAL_VIDEOS_JSON__;\nlet activeStudio = \"ALL\";\nlet currentVideo = null;\nlet currentMode = \"hls\";\nlet hls = null;\n\nfunction esc(s) {\n  return String(s || \"\").replace(/[&<>\"']/g, c => ({ \"&\":\"&amp;\",\"<\":\"&lt;\",\">\":\"&gt;\",'\"':\"&quot;\",\"'\":\"&#39;\" }[c]));\n}\n\nfunction renderPills() {\n  const counts = { ALL: VIDEOS.length };\n  VIDEOS.forEach(v => { counts[v.studio] = (counts[v.studio] || 0) + 1; });\n  const studios = [\"ALL\", ...Object.keys(counts).filter(k => k !== \"ALL\").sort()];\n  document.getElementById(\"studioPills\").innerHTML = studios.map(st =>\n    `<button class=\"pill ${activeStudio === st ? \"active\" : \"\"}\" onclick=\"setStudio('${esc(st)}')\">${esc(st === \"ALL\" ? \"All\" : st)} (${counts[st] || 0})</button>`\n  ).join(\"\");\n}\n\nfunction setStudio(st) {\n  activeStudio = st;\n  renderPills();\n  renderGrid();\n}\n\nfunction getFiltered() {\n  const q = (document.getElementById(\"searchInput\").value || \"\").trim().toLowerCase();\n  const sort = document.getElementById(\"sortSelect\").value;\n  let list = VIDEOS.filter(v => {\n    if (activeStudio !== \"ALL\" && v.studio !== activeStudio) return false;\n    if (!q) return true;\n    const hay = `${v.title} ${v.studio} ${v.subsite} ${v.release_date} ${(v.models || []).join(\" \")}`.toLowerCase();\n    return hay.includes(q);\n  });\n  if (sort === \"length\") list.sort((a, b) => (b.length || 0) - (a.length || 0));\n  else if (sort === \"title\") list.sort((a, b) => a.title.localeCompare(b.title));\n  else list.sort((a, b) => String(b.uploaded).localeCompare(String(a.uploaded)));\n  return list;\n}\n\nfunction renderGrid() {\n  const items = getFiltered();\n  const grid = document.getElementById(\"grid\");\n  if (!items.length) {\n    grid.innerHTML = `<div class=\"empty\" style=\"grid-column:1/-1;\">No videos match your filter.</div>`;\n    return;\n  }\n  grid.innerHTML = items.map(v => `\n    <article class=\"card\" onclick=\"openPlayer('${esc(v.filecode)}')\">\n      <div class=\"thumb-wrap\">\n        <img src=\"${esc(v.thumbnail)}\" alt=\"${esc(v.title)}\" loading=\"lazy\"\n             onerror=\"if(this.dataset.fb && this.src!==this.dataset.fb){this.src=this.dataset.fb;}\"\n             data-fb=\"${esc(v.fallback_thumbnail)}\" />\n        <div class=\"play-overlay\"><div class=\"play-icon\"></div></div>\n        <span class=\"badge-studio ${esc(v.studio)}\">${esc(v.subsite || v.studio)}</span>\n        ${v.duration ? `<span class=\"badge-dur\">${esc(v.duration)}</span>` : \"\"}\n      </div>\n      <div class=\"card-body\">\n        <div class=\"card-title\">${esc(v.title)}</div>\n        ${v.models && v.models.length ? `<div class=\"models\">${esc(v.models.join(\", \"))}</div>` : \"\"}\n        <div class=\"card-sub\">\n          <span>${esc(v.release_date || v.uploaded.slice(0, 10))}</span>\n          <span>VOE · ${esc(v.filecode)}</span>\n        </div>\n      </div>\n    </article>\n  `).join(\"\");\n}\n\nfunction destroyHls() {\n  if (hls) {\n    try { hls.destroy(); } catch (_) {}\n    hls = null;\n  }\n  const v = document.getElementById(\"playerVideo\");\n  v.pause();\n  v.removeAttribute(\"src\");\n  v.load();\n  v.style.display = \"none\";\n  const ifr = document.getElementById(\"playerIframe\");\n  ifr.src = \"about:blank\";\n  ifr.style.display = \"none\";\n  const qs = document.getElementById(\"qualitySelect\");\n  qs.style.display = \"none\";\n  qs.innerHTML = \"\";\n}\n\nfunction showLoader(msg) {\n  document.getElementById(\"loaderText\").textContent = msg;\n  document.getElementById(\"playerLoader\").style.display = \"flex\";\n}\n\nfunction hideLoader() {\n  document.getElementById(\"playerLoader\").style.display = \"none\";\n}\n\nfunction playIframeFallback(videoObj, reason) {\n  destroyHls();\n  currentMode = \"iframe\";\n  document.getElementById(\"modeToggleBtn\").textContent = \"Switch to Native HLS\";\n  document.getElementById(\"playerModeBadge\").textContent = reason ? `VOE Iframe (${reason})` : \"VOE Iframe\";\n  const ifr = document.getElementById(\"playerIframe\");\n  ifr.src = videoObj.embed_url;\n  ifr.style.display = \"block\";\n  hideLoader();\n}\n\nfunction changeQuality(levelIdx) {\n  if (hls) hls.currentLevel = Number(levelIdx);\n}\n\nasync function playNativeHls(videoObj) {\n  destroyHls();\n  currentMode = \"hls\";\n  document.getElementById(\"modeToggleBtn\").textContent = \"Switch to Iframe\";\n  document.getElementById(\"playerModeBadge\").textContent = \"Native HD HLS (Ad-Free)\";\n  showLoader(\"Extracting VOE HD HLS stream...\");\n\n  let streamData;\n  try {\n    const r = await fetch(`/api/stream?code=${encodeURIComponent(videoObj.filecode)}&t=${Date.now()}`, { cache: \"no-store\" });\n    streamData = await r.json();\n    if (!streamData.ok || !streamData.hls) {\n      throw new Error(streamData.error || \"No HLS URL returned\");\n    }\n  } catch (err) {\n    playIframeFallback(videoObj, \"HLS fallback\");\n    return;\n  }\n\n  const v = document.getElementById(\"playerVideo\");\n  v.poster = videoObj.thumbnail || \"\";\n  v.style.display = \"block\";\n\n  let netRetries = 0;\n  let mediaRetries = 0;\n\n  if (window.Hls && Hls.isSupported()) {\n    hls = new Hls({\n      enableWorker: false,\n      manifestLoadingMaxRetry: 4,\n      manifestLoadingRetryDelay: 700,\n      levelLoadingMaxRetry: 4,\n      levelLoadingRetryDelay: 700,\n      fragLoadingMaxRetry: 6,\n      fragLoadingRetryDelay: 700,\n      fragLoadingTimeOut: 30000,\n      maxBufferLength: 30,\n      maxMaxBufferLength: 60,\n    });\n    hls.loadSource(streamData.hls);\n    hls.attachMedia(v);\n    hls.on(Hls.Events.MANIFEST_PARSED, (_, data) => {\n      hideLoader();\n      if (data.levels && data.levels.length > 1) {\n        const qs = document.getElementById(\"qualitySelect\");\n        qs.innerHTML = `<option value=\"-1\">Auto</option>` + data.levels\n          .map((lvl, i) => `<option value=\"${i}\">${lvl.height ? lvl.height + \"p\" : \"Level \" + (i + 1)}</option>`)\n          .join(\"\");\n        qs.style.display = \"inline-block\";\n      }\n      v.play().catch(() => {});\n    });\n    hls.on(Hls.Events.ERROR, (_, d) => {\n      if (!d.fatal) return;\n      const code = d.response?.code || 0;\n      if (d.type === Hls.ErrorTypes.MEDIA_ERROR && mediaRetries < 2) {\n        mediaRetries++;\n        hls.recoverMediaError();\n        return;\n      }\n      if (d.type === Hls.ErrorTypes.NETWORK_ERROR && code !== 403 && code !== 410 && netRetries < 2) {\n        netRetries++;\n        hls.startLoad();\n        return;\n      }\n      playIframeFallback(videoObj, \"Stream fallback\");\n    });\n  } else if (v.canPlayType(\"application/vnd.apple.mpegurl\")) {\n    v.src = streamData.hls;\n    hideLoader();\n    v.play().catch(() => {});\n  } else {\n    playIframeFallback(videoObj, \"Browser fallback\");\n  }\n}\n\nfunction togglePlayerMode() {\n  if (!currentVideo) return;\n  if (currentMode === \"hls\") playIframeFallback(currentVideo, \"\");\n  else playNativeHls(currentVideo);\n}\n\nfunction openPlayer(code) {\n  const v = VIDEOS.find(x => x.filecode === code);\n  if (!v) return;\n  currentVideo = v;\n  document.getElementById(\"modalTitle\").textContent = v.title + (v.release_date ? ` (${v.release_date})` : \"\");\n  document.getElementById(\"openVoeLink\").href = v.watch_url;\n  const parts = [v.studio, v.subsite, v.duration, v.models && v.models.length ? v.models.join(\", \") : \"\"].filter(Boolean);\n  document.getElementById(\"modalMeta\").textContent = parts.join(\" · \");\n  document.getElementById(\"playerModal\").classList.add(\"open\");\n  document.body.style.overflow = \"hidden\";\n  playNativeHls(v);\n}\n\nfunction closeModal() {\n  document.getElementById(\"playerModal\").classList.remove(\"open\");\n  document.body.style.overflow = \"\";\n  destroyHls();\n}\n\nfunction copyEmbed() {\n  if (!currentVideo) return;\n  navigator.clipboard.writeText(currentVideo.embed_url).then(() => {\n    const b = document.getElementById(\"copyBtn\");\n    if (!b) return;\n    b.textContent = \"Copied ✓\";\n    setTimeout(() => { b.textContent = \"Copy Embed\"; }, 1500);\n  }).catch(() => {});\n}\n\nasync function refreshLive() {\n  const btn = document.getElementById(\"refreshBtn\");\n  btn.disabled = true;\n  btn.textContent = \"↻ Refreshing...\";\n  try {\n    const r = await fetch(\"/api/videos?t=\" + Date.now(), { cache: \"no-store\" });\n    const data = await r.json();\n    if (Array.isArray(data.videos)) {\n      VIDEOS = data.videos;\n      document.getElementById(\"statusLine\").textContent = `Loaded ${VIDEOS.length} video(s) · Updated ${data.fetched_at}`;\n      renderPills();\n      renderGrid();\n    }\n  } finally {\n    btn.disabled = false;\n    btn.textContent = \"↻ Refresh\";\n  }\n}\n\ndocument.getElementById(\"searchInput\").addEventListener(\"input\", renderGrid);\ndocument.getElementById(\"sortSelect\").addEventListener(\"change\", renderGrid);\ndocument.addEventListener(\"keydown\", e => { if (e.key === \"Escape\") closeModal(); });\n\nrenderPills();\nrenderGrid();\n</script>\n</body>\n</html>";

// ─── VOE Stream Decoder & HLS Extractor (from takeidea.js) ──────────────────
const b64DecodeUtf8 = (s) => new TextDecoder().decode(Uint8Array.from(atob(s), (c) => c.charCodeAt(0)));

function decodeVoe(blob) {
  let s = blob.replace(/[a-zA-Z]/g, (c) => {
    const b = c <= "Z" ? 65 : 97;
    return String.fromCharCode(((c.charCodeAt(0) - b + 13) % 26) + b);
  });
  for (const j of ["@$", "^^", "~@", "%?", "*~", "!!", "#&"]) {
    s = s.split(j).join("");
  }
  s = atob(s);
  s = [...s].map((c) => String.fromCharCode(c.charCodeAt(0) - 3)).reverse().join("");
  return JSON.parse(b64DecodeUtf8(s));
}

async function fetchHtml(url, referer = "https://voe.sx/") {
  const r = await fetch(url, {
    headers: { "User-Agent": UA, Referer: referer, Accept: "text/html,*/*" },
    redirect: "follow",
  });
  return { text: await r.text(), status: r.status, url: r.url || url };
}

async function resolveVoeHls(embedUrl) {
  let page = await fetchHtml(embedUrl, "https://voe.sx/");
  for (let i = 0; i < 4 && !page.text.includes('type="application/json"'); i++) {
    const m = page.text.match(/window\.location\.href\s*=\s*['"](https?:[^'"]+)['"]/);
    if (!m) break;
    page = await fetchHtml(m[1], page.url || embedUrl);
  }
  const m = page.text.match(/<script[^>]+type=["']application\/json["'][^>]*>\s*(\[[\s\S]*?\])\s*<\/script>/i);
  if (!m) throw new Error("VOE payload not found");
  const data = decodeVoe(JSON.parse(m[1])[0]);
  const finalOrigin = new URL(page.url || embedUrl).origin + "/";
  return {
    hls: data.source || null,
    direct: data.direct_access_url || null,
    referer: finalOrigin,
  };
}

// ─── Fast HLS Proxy (Zero-Copy Segment Streaming, from takeidea.js) ─────────
function rewriteM3u8(text, baseUrl, origin, ref = "") {
  const refSuffix = ref ? `&ref=${encodeURIComponent(ref)}` : "";
  const wrap = (u) => `${origin}/proxy?url=${encodeURIComponent(new URL(u, baseUrl).href)}${refSuffix}`;
  return text
    .split(/\r?\n/)
    .map((line) => {
      const t = line.trim();
      if (!t) return line;
      if (t.startsWith("#")) return line.replace(/URI="([^"]+)"/g, (_, uri) => `URI="${wrap(uri)}"`);
      return wrap(t);
    })
    .join("\n");
}

async function handleProxy(request, u) {
  const target = u.searchParams.get("url");
  const ref = u.searchParams.get("ref") || "";
  if (!target || !/^https:\/\//i.test(target)) {
    return new Response("Invalid url", { status: 400, headers: CORS });
  }
  const parsed = new URL(target);
  if (/^(localhost|127\.|10\.|192\.168\.|169\.254\.|\[::1\])/i.test(parsed.hostname)) {
    return new Response("Blocked", { status: 403, headers: CORS });
  }

  const reqHeaders = new Headers({ "User-Agent": UA, Accept: "*/*" });
  if (/^https?:\/\//i.test(ref)) {
    reqHeaders.set("Referer", ref);
    try {
      reqHeaders.set("Origin", new URL(ref).origin);
    } catch (_) {}
  }
  const range = request.headers.get("Range");
  if (range) reqHeaders.set("Range", range);

  const upstream = await fetch(target, {
    method: request.method === "HEAD" ? "HEAD" : "GET",
    headers: reqHeaders,
    redirect: "follow",
  });

  const ct = upstream.headers.get("content-type") || "";
  const pathLower = parsed.pathname.toLowerCase();
  const maybePlaylist =
    request.method !== "HEAD" &&
    upstream.ok &&
    (pathLower.endsWith(".m3u8") || pathLower.endsWith(".txt") || /mpegurl/i.test(ct));

  if (maybePlaylist) {
    const body = await upstream.text();
    if (body.trimStart().startsWith("#EXTM3U")) {
      const rewritten = rewriteM3u8(body, upstream.url || target, u.origin, ref);
      return new Response(rewritten, {
        status: 200,
        headers: {
          ...CORS,
          "Content-Type": "application/vnd.apple.mpegurl; charset=utf-8",
          "Cache-Control": "no-store",
        },
      });
    }
    return new Response(body, { status: upstream.status, headers: { ...CORS, "Content-Type": ct || "text/plain" } });
  }

  const h = new Headers(CORS);
  for (const k of ["content-type", "content-length", "content-range", "accept-ranges", "cache-control"]) {
    const v = upstream.headers.get(k);
    if (v) h.set(k, v);
  }
  return new Response(request.method === "HEAD" ? null : upstream.body, { status: upstream.status, headers: h });
}

// ─── VOE Account File List + Original Studio Metadata Matching ──────────────
function normalizeTitle(s) {
  return String(s || "")
    .replace(/\.mp4$/i, "")
    .replace(/\(\s*\d{1,2}\s+[a-z]{3}\s+\d{4}\s*\)/gi, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

function extractDateFromTitle(s) {
  const m = String(s || "").match(/\(\s*(\d{1,2}\s+[a-z]{3}\s+\d{4})\s*\)/i);
  return m ? m[1] : "";
}

function cleanDisplayTitle(s) {
  return String(s || "")
    .replace(/\.mp4$/i, "")
    .replace(/\(\s*\d{1,2}\s+[a-z]{3}\s+\d{4}\s*\)/gi, "")
    .trim();
}

function findStudioMeta(rawTitle) {
  const key = normalizeTitle(rawTitle);
  if (!key) return null;
  if (STUDIO_META[key]) return STUDIO_META[key];
  for (const [k, val] of Object.entries(STUDIO_META)) {
    if (k.length >= 10 && (key.includes(k) || k.includes(key))) {
      return val;
    }
  }
  return null;
}

function pickVoeFallbackThumb(item) {
  const thumbs = Array.isArray(item.thumbnails) ? item.thumbnails : [];
  const l5 = thumbs.find((t) => t && t.url && /_L5\.jpg/i.test(t.url));
  if (l5) return l5.url;
  const last = thumbs[thumbs.length - 1];
  if (last && last.url) return last.url;
  return item.filecode ? `https://i.voe.sx/cache/${item.filecode}_storyboard_L5.jpg` : "";
}

function formatDuration(sec) {
  const n = Number(sec) || 0;
  if (n <= 0) return "";
  const h = Math.floor(n / 3600);
  const m = Math.floor((n % 3600) / 60);
  const s = Math.floor(n % 60);
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${m}:${String(s).padStart(2, "0")}`;
}

async function fetchAllVoeVideos() {
  const all = [];
  let page = 1;
  const maxPages = 15;

  while (page <= maxPages) {
    const url = `${VOE_LIST_API}?key=${encodeURIComponent(VOE_API_KEY)}&per_page=100&page=${page}`;
    const resp = await fetch(url, {
      headers: { "User-Agent": UA, Accept: "application/json" },
      cf: { cacheTtl: 0, cacheEverything: false },
    });
    if (!resp.ok) {
      throw new Error(`VOE API returned HTTP ${resp.status}`);
    }
    const payload = await resp.json();
    const res = payload && payload.result ? payload.result : {};
    const rows = Array.isArray(res.data) ? res.data : [];
    for (const item of rows) {
      const code = item.filecode || item.file_code;
      if (!code) continue;
      const rawTitle = item.title || item.name || code;
      const meta = findStudioMeta(rawTitle);
      const fallbackThumb = pickVoeFallbackThumb(item);
      all.push({
        filecode: code,
        raw_title: rawTitle,
        title: cleanDisplayTitle(rawTitle),
        release_date: (meta && meta.date) || extractDateFromTitle(rawTitle) || "",
        uploaded: item.uploaded || "",
        length: Number(item.length) || 0,
        duration: formatDuration(item.length),
        studio: (meta && meta.studio) || "Other",
        subsite: (meta && meta.subsite) || "",
        models: (meta && meta.models) || [],
        thumbnail: (meta && meta.thumb) || fallbackThumb,
        fallback_thumbnail: fallbackThumb,
        embed_url: `https://voe.sx/e/${code}`,
        watch_url: `https://voe.sx/${code}`,
      });
    }
    const lastPage = Number(res.last_page) || page;
    if (rows.length === 0 || page >= lastPage) break;
    page += 1;
  }
  return all;
}

function renderHtml(initialVideos, fetchedAt) {
  const safeJson = JSON.stringify(initialVideos).replace(/<\//g, "<\\/");
  return HTML_TEMPLATE
    .replace("__INITIAL_COUNT__", String(initialVideos.length))
    .replace("__FETCHED_AT__", fetchedAt)
    .replace("__INITIAL_VIDEOS_JSON__", safeJson);
}

export default {
  async fetch(request) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS });
    }

    const url = new URL(request.url);
    const noCacheHeaders = {
      ...CORS,
      "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
      Pragma: "no-cache",
    };

    try {
      // 1. HLS / segment proxy
      if (url.pathname === "/proxy") {
        return await handleProxy(request, url);
      }

      // 2. VOE stream extractor API (/api/stream?code=<filecode>)
      if (url.pathname === "/api/stream") {
        const code = (url.searchParams.get("code") || "").trim();
        if (!code || !/^[A-Za-z0-9_-]+$/.test(code)) {
          return new Response(JSON.stringify({ ok: false, error: "Invalid filecode" }), {
            status: 400,
            headers: { "Content-Type": "application/json; charset=utf-8", ...noCacheHeaders },
          });
        }
        const embedUrl = `https://voe.sx/e/${code}`;
        const resolved = await resolveVoeHls(embedUrl);
        if (!resolved.hls) {
          return new Response(JSON.stringify({ ok: false, error: "VOE HLS source not found", embed_url: embedUrl }), {
            status: 404,
            headers: { "Content-Type": "application/json; charset=utf-8", ...noCacheHeaders },
          });
        }
        const proxiedHls = `${url.origin}/proxy?url=${encodeURIComponent(resolved.hls)}&ref=${encodeURIComponent(resolved.referer)}`;
        return new Response(
          JSON.stringify({
            ok: true,
            filecode: code,
            hls: proxiedHls,
            raw_hls: resolved.hls,
            embed_url: embedUrl,
          }),
          { headers: { "Content-Type": "application/json; charset=utf-8", ...noCacheHeaders } }
        );
      }

      // 3. Live VOE file list JSON API
      const videos = await fetchAllVoeVideos();
      const fetchedAt = new Date().toISOString().replace("T", " ").slice(0, 19) + " UTC";

      if (url.pathname === "/api/videos") {
        return new Response(JSON.stringify({ ok: true, count: videos.length, fetched_at: fetchedAt, videos }), {
          headers: { "Content-Type": "application/json; charset=utf-8", ...noCacheHeaders },
        });
      }

      // 4. Main website UI
      return new Response(renderHtml(videos, fetchedAt), {
        headers: { "Content-Type": "text/html; charset=utf-8", ...noCacheHeaders },
      });
    } catch (err) {
      return new Response(
        JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err) }),
        { status: 502, headers: { "Content-Type": "application/json; charset=utf-8", ...noCacheHeaders } }
      );
    }
  },
};
