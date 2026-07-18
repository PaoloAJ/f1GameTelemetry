def main():
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", 20777))
    while True:
        data, addr = s.recvfrom(2048)
        print(f"{len(data)} bytes from {addr}")


if __name__ == "__main__":
    main()
