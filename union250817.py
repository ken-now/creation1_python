import sklearn.datasets
import sklearn.svm
import PIL.Image
import numpy
import socket
import binascii # バイト列と16進数文字列の変換用
from typing import Union
import time
from picamera import PiCamera

# --- PLCとの通信設定 ---
PLC_IP_ADDRESS = "169.254.27.11"  # PLCのIPアドレス
PLC_PORT = 5015                   # PLCのMCプロトコルポート番号 (TCP)
TIMEOUT_SECONDS = 5               # タイムアウト時間 (秒)

# --- MCプロトコル共通ヘッダ部・共通定数 ---
SUBHEADER = b'\x50\x00'         # サブヘッダ (0x5000)
NETWORK_NO = b'\x00'            # ネットワーク番号 (0x00)
PC_NO = b'\xff'                 # PC番号 (0xFF)
IO_NO = b'\xff\x03'             # 要求先ユニットI/O番号 (0x03FF) - リトルエンディアン
UNIT_STATION_NO = b'\x00'       # 要求先ユニット局番 (0x00)
CPU_MONITOR_TIMER = b'\x10\x00' # CPU監視タイマ (1秒 = 0x0010) - リトルエンディアン
SUB_CMD_NORMAL = b'\x00\x00'    # 読取・書込共通サブコマンド: 通常読み書き (0x0000)
DEVICE_CODE_D_WORD = b'\xa8'    # 読取・書込共通デバイスコード (’D’デバイス用)

# --- PLCからの読出関数 ---
def read_plc_device(ip_address: str, port: int, device_name: str, read_size: int = 1) -> Union[int, None]:
    """
    三菱シーケンサの指定されたデバイスから値を読み出します。
    Args:
        ip_address (str): PLCのIPアドレス。
        port (int): PLCのポート番号。
        device_name (str): 読み出すデバイス名 (例: 'D0', 'D100')。
        read_size (int): 読み出すワード数 (デフォルトは1ワード)。

    Returns:
        int | None: 読み出したデバイスの値 (成功した場合) または None (失敗した場合)。
    """
    print(f"--- {device_name} ワード読み出し ---")

    # コマンド: ワードデバイス一括読み出し (0x0401)
    CMD_READ_WORD = b'\x01\x04' # リトルエンディアン

    # デバイス名の解析 (例: D0 -> D, 0)
    if not (device_name[0].upper() == 'D' and device_name[1:].isdigit()):
        print(f"エラー: 無効なデバイス名 '{device_name}' です。Dで始まり数字が続く形式である必要があります。")
        return None
    
    device_address = int(device_name[1:])
    # 先頭デバイスアドレス (3バイト リトルエンディアン)
    head_device_bytes = device_address.to_bytes(3, 'little')
    # 読み出し点数 (2バイト リトルエンディアン)
    read_size_bytes = read_size.to_bytes(2, 'little')

    # 要求データ部構築
    read_request_data_part = CPU_MONITOR_TIMER + CMD_READ_WORD + SUB_CMD_NORMAL + \
                             head_device_bytes + DEVICE_CODE_D_WORD + read_size_bytes

    # 要求データ長
    read_req_data_length = len(read_request_data_part).to_bytes(2, 'little')

    # 読み出し要求フレームの構築
    read_request_frame = SUBHEADER + NETWORK_NO + PC_NO + IO_NO + UNIT_STATION_NO + \
                         read_req_data_length + read_request_data_part

    print(f"構築された{device_name}読み出し要求フレーム (HEX): {binascii.hexlify(read_request_frame).decode('ascii').upper()}")

    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(TIMEOUT_SECONDS)

        print(f"PLC {ip_address}:{port} に接続中 (読み出し)...")
        sock.connect((ip_address, port))
        print(f"接続しました。")

        sock.sendall(read_request_frame)
        print(f"{device_name}読み出し要求送信完了。応答待機中...")

        response_frame = sock.recv(1024)
        print(f"{device_name}読み出し応答受信 (HEX): {binascii.hexlify(response_frame).decode('ascii').upper()}")

        if len(response_frame) >= 11:
            completion_code = int.from_bytes(response_frame[9:11], 'little')
            if completion_code == 0x0000:
                # 読み出しデータは完了コードの次から始まる
                data_start_index = 11
                expected_data_length = read_size * 2 # 1ワード2バイト
                if len(response_frame) >= data_start_index + expected_data_length:
                    # 読み出したバイト列を結合して整数に変換 (複数ワード対応)
                    read_value_bytes = response_frame[data_start_index : data_start_index + expected_data_length]
                    read_value = int.from_bytes(read_value_bytes, 'little')
                    print(f"{device_name}から読み込んだ値: {read_value}")
                    return read_value
                else:
                    print(f"{device_name}読み出しエラー: 応答データ部が不足しています。")
            else:
                print(f"{device_name}読み出しエラー: PLCからエラー応答コードを受信しました: {hex(completion_code)}")
        else:
            print(f"{device_name}読み出しエラー: 不完全な応答フレームを受信しました。長さ: {len(response_frame)}バイト")

    except socket.timeout:
        print(f"{device_name}読み出しエラー: PLCからの応答がタイムアウトしました ({TIMEOUT_SECONDS}秒)。")
    except ConnectionRefusedError:
        print(f"{device_name}読み出しエラー: 接続が拒否されました。PLCの電源が入っているか、IPアドレスが正しいか確認してください。")
    except Exception as e:
        print(f"{device_name}読み出し予期せぬエラー: {e}")
    finally:
        if sock:
            sock.close()
            print(f"{device_name}読み出し接続を閉じました。")
    return None

# --- PLCへの書込関数 ---
def write_plc_device(ip_address: str, port: int, device_name: str, value: int, write_size: int = 1) -> bool:
    """
    三菱シーケンサの指定されたデバイスに値を書き込みます。
    Args:
        ip_address (str): PLCのIPアドレス。
        port (int): PLCのポート番号。
        device_name (str): 書き込むデバイス名 (例: 'D0', 'D100')。
        value (int): 書き込む値。
        write_size (int): 書き込むワード数 (デフォルトは1ワード)。

    Returns:
        bool: 書き込みが成功した場合は True、失敗した場合は False。
    """
    print(f"--- {device_name} ワード書き込み (値: {value}) ---")

    # コマンド: ワードデバイス一括書き込み (0x1401)
    CMD_WRITE_WORD = b'\x01\x14' # リトルエンディアン

    # デバイス名の解析 (例: D0 -> D, 0)
    if not (device_name[0].upper() == 'D' and device_name[1:].isdigit()):
        print(f"エラー: 無効なデバイス名 '{device_name}' です。Dで始まり数字が続く形式である必要があります。")
        return False

    device_address = int(device_name[1:])
    # 先頭デバイスアドレス (3バイト リトルエンディアン)
    head_device_bytes = device_address.to_bytes(3, 'little')
    # 書き込み点数 (2バイト リトルエンディアン)
    write_size_bytes = write_size.to_bytes(2, 'little')
    # 書き込み値 (2バイト リトルエンディアン)
    value_to_write_bytes = value.to_bytes(2 * write_size, 'little') # 複数ワード書き込み対応

    # 要求データ部構築
    write_request_data_part = CPU_MONITOR_TIMER + CMD_WRITE_WORD + SUB_CMD_NORMAL + \
                              head_device_bytes + DEVICE_CODE_D_WORD + write_size_bytes + value_to_write_bytes

    # 要求データ長
    write_req_data_length = len(write_request_data_part).to_bytes(2, 'little')

    # 書き込み要求フレームの構築
    write_request_frame = SUBHEADER + NETWORK_NO + PC_NO + IO_NO + UNIT_STATION_NO + \
                          write_req_data_length + write_request_data_part

    print(f"構築された{device_name}書き込み要求フレーム (HEX): {binascii.hexlify(write_request_frame).decode('ascii').upper()}")

    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(TIMEOUT_SECONDS)

        print(f"PLC {ip_address}:{port} に接続中 (書き込み)...")
        sock.connect((ip_address, port))
        print(f"接続しました。")

        sock.sendall(write_request_frame)
        print(f"{device_name}書き込み要求送信完了。応答待機中...")

        response_frame = sock.recv(1024)
        print(f"{device_name}書き込み応答受信 (HEX): {binascii.hexlify(response_frame).decode('ascii').upper()}")

        if len(response_frame) >= 11:
            completion_code = int.from_bytes(response_frame[9:11], 'little')
            if completion_code == 0x0000:
                print(f"{device_name}に値 '{value}' の書き込みに成功しました。")
                return True
            else:
                print(f"{device_name}書き込みエラー: PLCからエラー応答コードを受信しました: {hex(completion_code)}")
        else:
            print(f"{device_name}書き込みエラー: 不完全な応答フレームを受信しました。長さ: {len(response_frame)}バイト")


    except socket.timeout:
        print(f"{device_name}書き込みエラー: PLCからの応答がタイムアウトしました ({TIMEOUT_SECONDS}秒)。")
    except ConnectionRefusedError:
        print(f"{device_name}書き込みエラー: 接続が拒否されました。PLCの電源が入っているか、IPアドレスが正しいか確認してください。")
    except Exception as e:
        print(f"{device_name}書き込み予期せぬエラー: {e}")
    finally:
        if sock:
            sock.close()
            print(f"{device_name}書き込み接続を閉じました。")
    return False

# --- 画像を数値化する関数 ---
def imageToData(filename):
    
    grayImage = PIL.Image.open(filename).convert("L")
    grayImage = grayImage.resize((8,8), PIL.Image.ANTIALIAS)
    
    numImage = numpy.asarray(grayImage, dtype = float)
    numImage = numpy.floor(16 - 16 * (numImage/ 256))
    numImage = numImage.flatten()
    
    return numImage

# --- 数値を判定する関数 ---
def predictDigits(data):
    digits = sklearn.datasets.load_digits()
    
    clf = sklearn.svm.SVC(gamma = 0.001)
    clf.fit(digits.data, digits.target)
    n = clf.predict([data])
    
    print("ワーク識別番号は", n)

    return n[0] #配列の最初の要素(整数)を返す

# --- ここからメインプログラム ---
if __name__ == "__main__":
    while True:         #無限ループ
        d0_value = 0    # D0ワードの初期化

        while d0_value != 1:# 1秒ごとにD0ワードの読み出し
             d0_value = read_plc_device(PLC_IP_ADDRESS, PLC_PORT, 'D0')
             time.sleep(1)
    
        # ラズパイカメラでワークを撮像
        camera = PiCamera()
        camera.resolution = (640, 480)
        camera.start_preview()
        time.sleep(2)
        camera.capture('/home/ken/ドキュメント/union/photo.jpg')
        camera.stop_preview()

        # 画像を数値化
        data = imageToData("photo.jpg")
        # AIが判定した数字を取り込み
        work_no = predictDigits(data)

        # D1,D2ワードへワークナンバーを書き込み 
        work_no = int(work_no)#numpy.32型をint型に変換
        value_to_write_multiple = (work_no << 16) | 1 # D1=1, D2=ワークナンバー
        write_success_multiple = write_plc_device(PLC_IP_ADDRESS, PLC_PORT, 'D1', value_to_write_multiple, write_size=2)
        if write_success_multiple :
            print(f"D1,D2への書き込み処理が成功しました。")
        else:
            print(f"D1,D2への書き込み処理が失敗しました。")
    
        print("\n" + "-"*40 + "\n") # 区切り線
       
       # シーケンサ側がD0に'0'を書き込んだことを確認 
        while d0_value != 0:# 1秒ごとにD0ワードの読み出し
             d0_value = read_plc_device(PLC_IP_ADDRESS, PLC_PORT, 'D0')
             time.sleep(1)  
        print(f"1サイクル完了しました。")

   
