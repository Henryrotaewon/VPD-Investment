"""예행: 진짜 시세로 한 번 돌려 보고 장부는 버린다. 성적이 아니다."""
import tempfile, paper
d = tempfile.mkdtemp(); paper.main(d, True); print("-- 같은 날 다시 부르면"); paper.main(d, True); print(open(d + "/ledger.csv").read())
